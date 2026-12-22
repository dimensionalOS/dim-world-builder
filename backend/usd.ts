// Saved worlds as USD files (<projectsDir>/<name>/scene.usda), read and written by the Python worker (cooker/usd_worker.py).

import { usdDescription } from "../src/world/usd.ts";
import {
  importItems,
  type ImportMeta,
  type Inspected,
  projectFromInspected,
} from "../src/world/usd_read.ts";
import { keyedProject, packageName } from "../src/world/keys.ts";
import { withSpawnItems } from "../src/world/spawns.ts";
import type { MeshAsset, Project } from "../src/world/types.ts";

export interface UsdPaths {
  root: string;
  cookerDir: string;
  dataDir: string;
  projectsDir: string;
  uv: string;
}

type Pending = {
  resolve: (value: unknown) => void;
  reject: (error: Error) => void;
};

/** one long-lived Python process; requests are JSON lines, answered in order */
export class UsdWorker {
  #child: Deno.ChildProcess | null = null;
  #writer: WritableStreamDefaultWriter<Uint8Array> | null = null;
  #pending = new Map<number, Pending>();
  #next = 1;
  #paths: UsdPaths;

  constructor(paths: UsdPaths) {
    this.#paths = paths;
  }

  #start() {
    const child = new Deno.Command(this.#paths.uv, {
      args: [
        "run",
        "--frozen",
        "--project",
        this.#paths.cookerDir,
        "python",
        `${this.#paths.cookerDir}/usd_worker.py`,
      ],
      cwd: this.#paths.cookerDir,
      stdin: "piped",
      stdout: "piped",
      stderr: "inherit",
      env: {
        UV_PROJECT_ENVIRONMENT: `${this.#paths.dataDir}/cooker-venv`,
        PYTHONUNBUFFERED: "1",
      },
    }).spawn();
    this.#child = child;
    this.#writer = child.stdin.getWriter();
    const decoder = new TextDecoder();
    (async () => {
      let buffer = "";
      const reader = child.stdout.getReader();
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.trim()) continue;
          const reply = JSON.parse(line) as {
            id: number;
            ok: boolean;
            result?: unknown;
            error?: string;
          };
          const waiting = this.#pending.get(reply.id);
          this.#pending.delete(reply.id);
          if (reply.ok) waiting?.resolve(reply.result);
          else {waiting?.reject(
              new Error(reply.error ?? "the USD worker failed"),
            );}
        }
      }
    })().catch(() => {}).finally(() => {
      // it exited: fail what's waiting, start again on the next request
      for (const waiting of this.#pending.values()) {
        waiting.reject(new Error("the USD worker exited"));
      }
      this.#pending.clear();
      this.#child = null;
      this.#writer = null;
    });
  }

  /** stop the process (it starts again on the next request) */
  async close() {
    const child = this.#child;
    if (!child) return;
    await this.#writer?.close().catch(() => {});
    await child.status;
  }

  request<T>(cmd: string, args: Record<string, unknown>): Promise<T> {
    if (!this.#child) this.#start();
    const id = this.#next++;
    return new Promise<T>((resolve, reject) => {
      this.#pending.set(id, {
        resolve: resolve as (value: unknown) => void,
        reject,
      });
      this.#writer!.write(
        new TextEncoder().encode(JSON.stringify({ id, cmd, args }) + "\n"),
      )
        .catch((error) => {
          this.#pending.delete(id);
          reject(error);
        });
    });
  }
}

export interface Machine {
  assets: () => Promise<{ list: MeshAsset[]; dirs: Record<string, string> }>;
}

/** saved worlds as USD files, imports, export and the checks that read a world's USD */
export class WorldStore {
  /** reads and writes worlds */
  readonly worker: UsdWorker;
  /** the slow checks (clips, view images), so a big world's check never holds up opening or saving one */
  readonly checker: UsdWorker;
  #paths: UsdPaths;
  #machine: Machine;
  #cache = new Map<string, { mtime: number; project: Project }>();

  constructor(paths: UsdPaths, machine: Machine) {
    this.#paths = paths;
    this.#machine = machine;
    this.worker = new UsdWorker(paths);
    this.checker = new UsdWorker(paths);
  }

  async close() {
    await Promise.all([this.worker.close(), this.checker.close()]);
  }

  get importsDir() {
    return `${this.#paths.dataDir}/usd_imports`;
  }

  get assetsCache() {
    return `${this.#paths.dataDir}/usd_assets`;
  }

  file(name: string) {
    return `${this.#paths.projectsDir}/${name}/scene.usda`;
  }

  async description(project: Project) {
    const { list, dirs } = await this.#machine.assets();
    return usdDescription(
      project,
      Object.fromEntries(list.map((a) => [a.id, a])),
      {
        assetDirs: dirs,
        texture: (path) => `${this.#paths.root}/assets/${path.replace(/^\/+/, "")}`,
      },
    );
  }

  /** the saved world's names */
  async names(): Promise<string[]> {
    const names: string[] = [];
    try {
      for await (const entry of Deno.readDir(this.#paths.projectsDir)) {
        if (!entry.isDirectory || entry.name.startsWith(".")) continue;
        if (
          await exists(`${this.#paths.projectsDir}/${entry.name}/scene.usda`)
        ) {
          names.push(entry.name);
        }
      }
    } catch {
      // none yet
    }
    return names.sort();
  }

  async exists(name: string) {
    return await exists(this.file(name));
  }

  /** a saved world, or null */
  async load(name: string): Promise<Project | null> {
    const file = this.file(name);
    const stat = await Deno.stat(file).catch(() => null);
    if (!stat) return null;
    const mtime = stat.mtime?.getTime() ?? 0;
    const cached = this.#cache.get(name);
    // a cached world is current only while the files its imports reference in place are unchanged too
    if (cached && cached.mtime === mtime && await this.#importsCurrent(cached.project)) {
      return structuredClone(cached.project);
    }
    const { project } = await this.read(file, name);
    this.#cache.set(name, { mtime, project });
    return structuredClone(project);
  }

  /** save a world (its name is its file's folder); returns the file */
  async save(unkeyed: Project): Promise<string> {
    const project = keyedProject(withSpawnItems(unkeyed));
    const name = packageName(project.name);
    const file = this.file(name);
    await this.worker.request("write", {
      desc: await this.description(project),
      out: file,
      cacheDir: this.assetsCache,
    });
    const stat = await Deno.stat(file);
    this.#cache.set(name, {
      mtime: stat.mtime?.getTime() ?? 0,
      project: structuredClone(project),
    });
    return file;
  }

  /** a USD file as a project: its own items back as they were, imports kept, anything else imported fresh */
  async read(
    path: string,
    name: string,
  ): Promise<{ project: Project; ours: boolean }> {
    const inspected = await this.worker.request<Inspected>("inspect", { path });
    // imports of files outside this app's data (an export moved here, someone else's World Builder): copy them in
    for (const imported of inspected.imports) {
      if (imported.file && imported.file.startsWith(`${this.importsDir}/`)) {
        continue;
      }
      // referenced in place: an import made from the same files, unchanged since, is reused
      const made = await this.#madeFrom(imported);
      const id = made?.id ?? newImportId(imported.name);
      const meta = made?.meta ?? await this.prepareImport(id, imported.file);
      if (!made) await this.#dropStale(id, meta);
      const nodes = new Map(meta.prims.map((p) => [p.prim, p.node]));
      imported.id = id;
      imported.file = meta.file;
      imported.prims = meta.prims.map((p) => p.prim);
      imported.correction = meta.correction;
      for (const kept of imported.items) {
        if (kept.item.kind !== "usd") continue;
        kept.item.params = {
          ...kept.item.params,
          import: id,
          node: nodes.get(kept.prim) ?? kept.item.params.node,
          ...(kept.origin ? { origin: kept.origin } : {}),
        };
      }
      // an import draws everything its file has: a prim with no item yet (new since, or empty when first imported) gets one
      const had = new Set([...imported.items.map((kept) => kept.prim), ...(imported.hidden ?? [])]);
      const floor = imported.items[0]?.item.floor ?? "ground";
      // new prims sit as high as the ones already there (their lift), else on the floor at the import's lowest point
      const offOrigin = (k: (typeof imported.items)[number]) =>
        k.item.kind === "usd" ? k.position[2] - k.item.params.origin.position[2] : 0;
      const atOrigin = (k: (typeof imported.items)[number]) => {
        if (k.item.kind !== "usd") return false;
        const { position, rotation } = k.item.params.origin;
        return k.position.every((v, i) => Math.abs(v - position[i]) < 1e-6) &&
          k.rotation.every((v, i) => Math.abs(v - rotation[i]) < 1e-6);
      };
      const liftedOne = imported.items.find((k) => k.item.kind === "usd" && !atOrigin(k));
      const lift = liftedOne ? offOrigin(liftedOne) : undefined;
      // a prim added unlifted by an earlier read (exactly at its origin while the rest were lifted) joins the others
      for (const k of imported.items) {
        if (lift && atOrigin(k)) k.position = [k.position[0], k.position[1], k.position[2] + lift];
      }
      const fresh = importItems(id, meta, floor, 0, newItemId, lift).items;
      for (const [k, p] of meta.prims.entries()) {
        if (had.has(p.prim)) continue;
        // at the lifted pose importItems gave it (the bare origin left it under the floor the others were lifted to)
        imported.items.push({
          item: fresh[k],
          position: fresh[k].position,
          rotation: fresh[k].rotation,
          prim: p.prim,
        });
      }
    }
    const project = projectFromInspected(inspected, name);
    if (inspected.others.length) {
      // prims World Builder didn't write: the file itself becomes an import, minus what was taken as World Builder's
      const id = newImportId(inspected.root);
      const meta = await this.prepareImport(id, path, inspected.taken);
      const ground = [...project.floors].sort((a, b) => a.elevation - b.elevation)[0];
      const { record, items } = importItems(
        id,
        meta,
        ground.id,
        ground.elevation,
        newItemId,
      );
      project.usdImports = [...(project.usdImports ?? []), record];
      project.items.push(...items);
    }
    return { project: keyedProject(project), ours: inspected.project !== null };
  }

  /** an import in this app's data made as this would be (the same file, nothing hidden), with its files unchanged since */
  /** whether every in-place import of `project` was made from its source files as they are on disk now */
  async #importsCurrent(project: Project): Promise<boolean> {
    for (const imported of project.usdImports ?? []) {
      if (!imported.file || imported.file.startsWith(`${this.importsDir}/`)) continue;
      const meta = await Deno.readTextFile(`${this.importsDir}/${imported.id}/meta.json`)
        .then((text) => JSON.parse(text) as ImportMeta).catch(() => null);
      if (
        !meta || meta.stamp !== await this.worker.request<string>("stamp", { path: imported.file })
      ) return false;
    }
    return true;
  }

  async #madeFrom(imported: { file: string; stamp?: string | null }) {
    // reused only if made from the source files as they are now (the world's saved stamp may predate a change)
    const current = await this.worker.request<string>("stamp", { path: imported.file }).catch(() =>
      null
    );
    if (!current) return null;
    imported = { ...imported, stamp: current };
    const entries = await Array.fromAsync(Deno.readDir(this.importsDir)).catch(() =>
      [] as Deno.DirEntry[]
    );
    for (const entry of entries) {
      const meta = await Deno.readTextFile(`${this.importsDir}/${entry.name}/meta.json`)
        .then((text) => JSON.parse(text) as ImportMeta).catch(() => null);
      if (
        meta && meta.stamp === imported.stamp && meta.file === imported.file && !meta.hidden.length
      ) {
        return { id: entry.name, meta };
      }
    }
    return null;
  }

  /** imports made from the same file before it changed: nothing reuses them (a world reading one makes it anew) */
  async #dropStale(id: string, made: ImportMeta) {
    const entries = await Array.fromAsync(Deno.readDir(this.importsDir)).catch(() =>
      [] as Deno.DirEntry[]
    );
    for (const entry of entries) {
      if (entry.name === id) continue;
      const meta = await Deno.readTextFile(`${this.importsDir}/${entry.name}/meta.json`)
        .then((text) => JSON.parse(text) as ImportMeta).catch(() => null);
      if (meta?.file === made.file && meta.stamp !== made.stamp && !meta.hidden.length) {
        await Deno.remove(`${this.importsDir}/${entry.name}`, { recursive: true }).catch(() => {});
      }
    }
  }

  /** copy a USD file into this app's data as an import, with what the page draws it from */
  /** a USD file as an import: drawn from a display.glb made in this app's data; `copy`: the file (and all it uses) copied
   in too (an upload, which won't stay), else referenced where it is */
  async prepareImport(
    id: string,
    source: string,
    hidden: string[] = [],
    copy = false,
  ): Promise<ImportMeta> {
    return await this.worker.request<ImportMeta>("prepare_import", {
      source,
      outDir: `${this.importsDir}/${id}`,
      hidden,
      copy,
    });
  }

  #colliders = new Map<string, Promise<unknown>>();

  /** an import's collision.glb (its colliders per prim node), made the first time it's asked for; on the checker, so
   a big scene's never holds up saving */
  async importColliders(id: string): Promise<void> {
    const dir = `${this.importsDir}/${id}`;
    if (await Deno.stat(`${dir}/collision.glb`).then(() => true, () => false)) return;
    let made = this.#colliders.get(dir);
    if (!made) {
      made = this.checker.request("import_colliders", { dir }).finally(() => this.#colliders.delete(dir));
      this.#colliders.set(dir, made);
    }
    await made;
  }

  /** write the world as a folder of USD files + assets, or one .usdz; `clean`: the folder is this world's own export */
  async export(
    project: Project,
    out: string,
    form: "dir" | "usdz",
    rootFile = "scene.usda",
    clean = false,
  ) {
    return await this.worker.request<
      { path: string; files: string[]; unresolved: string[] }
    >(
      "export",
      {
        desc: await this.description(project),
        out,
        form,
        cacheDir: this.assetsCache,
        rootFile,
        clean,
      },
    );
  }

  /** the world written to a scratch file, for a check to read */
  async scratch<T>(
    project: Project,
    use: (scene: string) => Promise<T>,
  ): Promise<T> {
    const folder = await Deno.makeTempDir({ prefix: "dwb-scene-" });
    try {
      const scene = `${folder}/scene.usda`;
      await this.worker.request("write", {
        desc: await this.description(project),
        out: scene,
        cacheDir: this.assetsCache,
      });
      return await use(scene);
    } finally {
      await Deno.remove(folder, { recursive: true }).catch(() => {});
    }
  }
}

async function exists(path: string) {
  return await Deno.stat(path).then(() => true, () => false);
}

export const newItemId = () => crypto.randomUUID().replace(/-/g, "").slice(0, 12);

export const newImportId = (name: string) =>
  `${packageName(name || "imported").slice(0, 24)}_${crypto.randomUUID().slice(0, 6)}`;
