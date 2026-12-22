// dimos-app-server for dim-world-builder: serves the built page and the app's API on the unix socket Desktop gives.
//
// What Desktop passes: one env var, DIMOS_APP (JSON): { name, socket, dataDir, desktopUrl, ... }. Requests arrive with
// /apps/<name> already removed.
//
// The API, as dimos.yaml declares it:
//   POST /api/export                 public: write a world as USD, a folder or one .usdz (body: { project } | { name }, parentDir?, format?)
//   POST /api/save-as                public: save a saved world to a .usda/.usdz anywhere, kept up to date (body: { name, path })
//   POST /api/import-usd             public: bring a USD file's prims into a saved world as items (body: { name, path })
//   GET  /api/library                public: every placeable mesh asset (library + cooked imports)
//   GET  /api/projects               public: saved projects
//   POST /api/open                   public: open a world in the user's World Builder (body: { name } | { path: a USD file or folder } | { project })
//   GET|POST /api/views, POST /api/views/remove   public: a saved world's remembered camera views
//   GET  /api/views/image?name=&view=&width=&height=   public: a PNG of the world from one view (MuJoCo)
//   POST /api/check, GET /api/project/clips?name=   public: items whose collision shapes interpenetrate, classified
//   POST /api/gaps                   public: structure that almost meets (body: { name } | { project }, maxGap?)
//   POST /api/convert                public: cook a mesh file on this machine into an asset (body: { path, name?, height? })
//   POST /api/bake                   public: make an imported asset's detail levels again (body: { asset })
//   GET  /api/selection              public: the items selected in the most recently active page
//   POST /api/images?name=           public: store a JPEG/PNG (raw body) for image items; returns { id, src }
//   PATCH|DELETE /api/project/items  public: change / remove items of a saved world by id (or key)
//   GET  /api/project/history?name=, POST /api/project/undo   public: a world's saved versions; go back to one
//   GET|POST /api/camera             public: the latest page's view; move the open pages' views
//   POST /api/highlight              public: blink items in the open pages
//   POST /api/pages/reload           public: reload the open pages (all, or those showing one world)
//   POST /api/internal/selection     private: a page reports its world and selection (body: { world, ids, items })
//   POST /api/internal/camera        private: a page reports its view (body: { world, eye, target, fov })
//   GET|PUT /api/internal/projects/<name>   private: load / autosave one project
//   GET  /api/internal/last-opened   private: the world POST api/open opened last ({ name, at })
//   GET  /api/internal/linked        private: saved worlds that also save to a file elsewhere ({ name: path })
//   POST /api/internal/save-as       private: write the world to a .usda or .usdz anywhere; later saves go there too (body: { project, path })
//   POST /api/internal/render        private: the saved world from a camera, drawn by usdcam, published as the page's video
//   POST /api/internal/import-usd    private: copy a USD file in as an import (body: { path } or the file's bytes, ?ext=)
//   GET  /api/internal/import-usd/<job>?after=   private: an import's progress and result (the import + its prims)
//   POST /api/internal/import?name=&height=  private: upload a .glb/.gltf/.obj; cooks it in the background
//   GET  /api/internal/import/<job>?after=  private: a cook's progress and result (after: answers at its next change)
//   GET  /api/internal/dirs?path=    private: folders, USD files (and old .json worlds) under a path (the pickers)
//   GET  /files/library/<id>/<file>, /files/imports/<id>/<file>   private: mesh files
//   GET  /files/usd/<import>/display.glb   private: an import's prims to draw
//   GET  /files/usd/<import>/collision.glb private: its colliders per prim node (made on the first ask)
//   GET  /files/images/<id>.<ext>    private: uploaded reference photos
//   POST /api/splines/build          public: a spline network (roads, sidewalks) built: meshes per level, materials, step log, open edges
//   POST /api/splines/check          public: a network's open edges (cracks, T-junctions) per level
//   POST /api/splines/usd            public: a network written as USD (body: { splines, path })
//   GET  /files/spline-materials/<file>   public: a spline material's texture
//   (a world keeps its network as project.splines; saved and exported in its USD. cooker/README_spline_builder.md)

import { newImportId, newItemId, WorldStore } from "./usd.ts";
import { RustRender } from "./render.ts";
import { renderKey, RenderStream } from "./render_stream.ts";
import { importItems, type ImportMeta } from "../src/world/usd_read.ts";
import type { ImageParams, Item, MeshAsset, Project, Vec3 } from "../src/world/types.ts";
import { emptyProject } from "../src/world/defaults.ts";
import { testCourse } from "../src/world/examples.ts";
import { clutterYard } from "../src/world/examples_clutter.ts";
import { playground } from "../src/world/examples_playground.ts";
import { keyedProject, packageName, slug } from "../src/world/keys.ts";
import { mergeEdits } from "../src/world/merge.ts";
import { classifyClips, type Clip, isStructure, type RawClip } from "../src/world/clips.ts";
import { buildWorld } from "../src/world/geometry.ts";
import { withSpawnItems } from "../src/world/spawns.ts";

const app = JSON.parse(Deno.env.get("DIMOS_APP") ?? "{}") as {
  name?: string;
  socket?: string;
  dataDir?: string;
  desktopUrl?: string;
  zenohConnect?: string;
};
const flag = (name: string) => {
  const index = Deno.args.indexOf(`--${name}`);
  return index === -1 ? undefined : Deno.args[index + 1];
};
const root = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const frontend = flag("frontend") ?? `${root}/dist`;
const dataDir = app.dataDir ?? `${root}/.data`;
const libraryDir = `${root}/assets/library`;
const importsDir = `${dataDir}/imports`;
const projectsDir = `${dataDir}/projects`;
const imagesDir = `${dataDir}/images`;
const cookerDir = `${root}/cooker`;
const home = Deno.env.get("HOME") ?? "/";
const desktopUrl = app.desktopUrl ?? "http://127.0.0.1:5555";

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status, headers: { "content-type": "application/json" } });

async function readJson<T>(path: string, fallback: T): Promise<T> {
  try {
    return JSON.parse(await Deno.readTextFile(path)) as T;
  } catch {
    return fallback;
  }
}

/** library assets ship with the app; imports are cooked into dataDir. `base` is the page's URL for their files. */
async function assets(): Promise<{ list: MeshAsset[]; dirs: Record<string, string> }> {
  const list: MeshAsset[] = [];
  const dirs: Record<string, string> = {};
  for (const asset of await readJson<MeshAsset[]>(`${libraryDir}/index.json`, [])) {
    list.push({ ...asset, base: `files/library/${asset.id}` });
    dirs[asset.id] = `${libraryDir}/${asset.id}`;
  }
  try {
    for await (const entry of Deno.readDir(importsDir)) {
      if (!entry.isDirectory) continue;
      const meta = await readJson<MeshAsset | null>(`${importsDir}/${entry.name}/meta.json`, null);
      if (!meta) continue;
      list.push({
        ...meta,
        id: entry.name,
        category: "imported",
        base: `files/imports/${entry.name}`,
      });
      dirs[entry.name] = `${importsDir}/${entry.name}`;
    }
  } catch {
    // no imports yet
  }
  list.push(...await libraryModels(dirs));
  return { list, dirs };
}

// the model library: one folder per model (model.usda with its lod variants, model.glb, thumb.png, meta.json), read
// where it is and never written (scenes reference its models); recording2sim keeps it in ~/.cache/recording2sim/assets
const modelsDir = (flag("models") ?? Deno.env.get("DIM_WORLD_BUILDER_MODELS") ??
  `${home}/.cache/recording2sim/assets`)
  .replace(/\/$/, "");
const modelSizesFile = `${dataDir}/model_sizes.json`;

async function libraryModels(dirs: Record<string, string>): Promise<MeshAsset[]> {
  const found: {
    folder: string;
    usd: string;
    stamp: string;
    meta: Record<string, unknown>;
    thumb: boolean;
  }[] = [];
  try {
    for await (const entry of Deno.readDir(modelsDir)) {
      const usd = `${modelsDir}/${entry.name}/model.usda`;
      const stat = await Deno.stat(usd).catch(() => null);
      const shown = await Deno.stat(`${modelsDir}/${entry.name}/model.glb`).then(
        () => true,
        () => false,
      );
      if (!entry.isDirectory || !stat || !shown) continue;
      const meta = await readJson<Record<string, unknown>>(
        `${modelsDir}/${entry.name}/meta.json`,
        {},
      );
      const thumb = await Deno.stat(`${modelsDir}/${entry.name}/thumb.png`).then(
        () => true,
        () => false,
      );
      found.push({
        folder: entry.name,
        usd,
        stamp: `${usd}:${stat.mtime?.getTime()}`,
        meta,
        thumb,
      });
    }
  } catch {
    return [];
  }
  // each model's size, measured once per version of its file
  const sizes = await readJson<Record<string, number[]>>(modelSizesFile, {});
  const missing = found.filter((m) => !sizes[m.stamp]);
  if (missing.length) {
    const measured = await store.worker.request<Record<string, number[]>>("model_sizes", {
      paths: missing.map((m) => m.usd),
    }).catch(() => ({} as Record<string, number[]>));
    for (const m of missing) if (measured[m.usd]) sizes[m.stamp] = measured[m.usd];
    await Deno.writeTextFile(modelSizesFile, JSON.stringify(sizes)).catch(() => {});
  }
  return found.sort((a, b) => a.folder.localeCompare(b.folder)).map((m) => {
    const id = `model_${m.folder}`;
    dirs[id] = `${modelsDir}/${m.folder}`;
    return {
      id,
      name: String(m.meta.name ?? m.folder),
      category: "models",
      size: (sizes[m.stamp] ?? [1, 1, 1]) as Vec3,
      base: `files/models/${m.folder}`,
      visuals: [],
      hulls: [],
      display: "model.glb",
      usd: m.usd,
      ...(m.thumb ? {} : { noThumb: true }),
      ...(m.meta.license ? { license: String(m.meta.license) } : {}),
      ...(m.meta.url ? { source: String(m.meta.url) } : {}),
    };
  });
}

// ── saved worlds: USD files (backend/usd.ts); worlds saved as .json by older versions are converted once ──

// usdcam (crates.io): the --usdcam flag, DIM_WORLD_BUILDER_USDCAM, or on the PATH
const rustRender = new RustRender(
  flag("usdcam") ?? Deno.env.get("DIM_WORLD_BUILDER_USDCAM") ?? "usdcam",
);

// its frames go to the page as video through Desktop's zenoh-gateway: zenoh-deno (the --zenoh-deno flag, its mod.ts)
const zenohDeno = flag("zenoh-deno") ?? Deno.env.get("DIM_WORLD_BUILDER_ZENOH_DENO");
const renderStream = zenohDeno ? new RenderStream(zenohDeno, app.zenohConnect ?? "") : null;

const store = new WorldStore({ root, cookerDir, dataDir, projectsDir, uv: uvBinary() }, { assets });

async function migrateJsonWorlds() {
  const found: string[] = [];
  try {
    for await (const entry of Deno.readDir(projectsDir)) {
      if (entry.isFile && entry.name.endsWith(".json")) found.push(entry.name);
    }
  } catch {
    return;
  }
  for (const file of found) {
    const project = projectIn(await readJson<unknown>(`${projectsDir}/${file}`, null));
    const name = file.replace(/\.json$/, "");
    try {
      if (project && !await store.exists(name)) await store.save({ ...project, name });
      await Deno.mkdir(`${projectsDir}/.json_backup`, { recursive: true });
      await Deno.rename(`${projectsDir}/${file}`, `${projectsDir}/.json_backup/${file}`);
    } catch (error) {
      console.error(`couldn't convert ${file} to USD: ${error}`);
    }
  }
}
const migrated = migrateJsonWorlds();

// ── cooking an upload: the app's own Python (cooker/, uv-locked), one job at a time per upload ──

interface CookJob {
  id: string;
  name: string;
  state: "running" | "done" | "failed";
  stage: string;
  progress: number;
  log: string[];
  asset?: MeshAsset;
}
const jobs = new Map<string, CookJob>();

// a job's progress, waited on: GET .../<job>?after=<what the caller last saw> answers at its next change, not by polling
const nextChange = new WeakMap<object, { promise: Promise<void>; resolve: () => void }>();
function changed(job: object) {
  nextChange.get(job)?.resolve();
  nextChange.delete(job);
}
async function jobAfter<J extends { state: string; stage: string; progress?: number }>(
  job: J,
  seen: string | null,
) {
  const now = () => `${job.state}:${job.stage}:${job.progress ?? ""}`;
  if (seen !== null && seen === now() && job.state === "running") {
    let waiting = nextChange.get(job);
    if (!waiting) {
      let resolve = () => {};
      const promise = new Promise<void>((r) => (resolve = r));
      waiting = { promise, resolve };
      nextChange.set(job, waiting);
    }
    await waiting.promise;
  }
  return { ...job, seen: now() };
}

// ── spline networks (roads, sidewalks): cooker/spline_builder, run per request; the spec in, JSON out ──
const splineMaterialsDir = Deno.env.get("DIM_WORLD_BUILDER_SPLINE_MATERIALS") ?? `${root}/assets/spline_materials`;

/** run `python -m spline_builder.cli <args>` with the network spec on stdin: its JSON answer, or an error */
async function splineCli(args: string[], spec: unknown): Promise<{ ok: boolean; code: number; value: unknown; error?: string }> {
  const child = new Deno.Command(uvBinary(), {
    args: ["run", "--frozen", "--project", cookerDir, "python", "-m", "spline_builder.cli", ...args],
    cwd: cookerDir,
    stdin: "piped",
    stdout: "piped",
    stderr: "piped",
    env: { UV_PROJECT_ENVIRONMENT: `${dataDir}/cooker-venv` },
  }).spawn();
  const writer = child.stdin.getWriter();
  await writer.write(new TextEncoder().encode(JSON.stringify(spec)));
  await writer.close();
  const output = await child.output();
  const text = new TextDecoder().decode(output.stdout).trim();
  // exit 2: built, with open edges (the answer says where); anything else not 0 failed
  if (output.code !== 0 && output.code !== 2) {
    const detail = new TextDecoder().decode(output.stderr).trim().split("\n").slice(-3).join(" ");
    return { ok: false, code: output.code, value: null, error: detail };
  }
  return { ok: true, code: output.code, value: JSON.parse(text || "null") };
}

/** the materials per level and look (spline_materials/materials.json; texture files named relative to it), as URLs
 * for the page or as paths on this machine (for USD) */
async function splineMaterials(asPaths = false): Promise<Record<string, Record<string, Record<string, unknown>>>> {
  const raw = await readJson<Record<string, Record<string, Record<string, unknown>>>>(`${splineMaterialsDir}/materials.json`, {});
  const out: Record<string, Record<string, Record<string, unknown>>> = {};
  for (const [level, looks] of Object.entries(raw)) {
    out[level] = {};
    for (const [look, spec] of Object.entries(looks)) {
      const s: Record<string, unknown> = { ...spec };
      for (const key of ["color", "normal", "roughness"]) {
        if (typeof s[key] === "string") s[key] = asPaths ? `${splineMaterialsDir}/${s[key]}` : `files/spline-materials/${s[key]}`;
      }
      out[level][look] = s;
    }
  }
  return out;
}

function uvBinary(): string {
  return flag("uv") ?? Deno.env.get("DIM_WORLD_BUILDER_UV") ?? "uv";
}

async function cook(job: CookJob, input: string, targetHeight: number | null) {
  const out = `${importsDir}/${job.id}`;
  const args = [
    "run",
    "--frozen",
    "--project",
    cookerDir,
    "python",
    `${cookerDir}/cook.py`,
    input,
    out,
    "--id",
    job.id,
    "--name",
    job.name,
    "--category",
    "imported",
    "--validate",
    "--thumb",
  ];
  if (targetHeight) args.push("--target-height", String(targetHeight));
  const command = new Deno.Command(uvBinary(), {
    args,
    stdout: "piped",
    stderr: "piped",
    env: { UV_PROJECT_ENVIRONMENT: `${dataDir}/cooker-venv`, PYTHONUNBUFFERED: "1" },
  });
  const child = command.spawn();
  const decoder = new TextDecoder();
  const read = async (stream: ReadableStream<Uint8Array>) => {
    let buffer = "";
    const reader = stream.getReader();
    while (true) {
      const { value: chunk, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(chunk, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        job.log.push(line);
        try {
          const event = JSON.parse(line);
          if (event.stage) job.stage = event.stage;
          if (typeof event.progress === "number") job.progress = event.progress;
          changed(job);
        } catch {
          // a plain log line (uv installing the environment, warnings)
        }
      }
    }
  };
  await Promise.all([read(child.stdout), read(child.stderr)]);
  const status = await child.status;
  await Deno.remove(input).catch(() => {});
  if (status.success) {
    const meta = await readJson<MeshAsset | null>(`${out}/meta.json`, null);
    job.asset = meta
      ? { ...meta, id: job.id, category: "imported", base: `files/imports/${job.id}` }
      : undefined;
    job.state = job.asset ? "done" : "failed";
    job.stage = job.asset ? "cooked" : "no meta.json written";
    job.progress = 1;
  } else {
    job.state = "failed";
    job.stage = status.code === 2 ? "quality check failed" : `cooker exited ${status.code}`;
    await Deno.remove(out, { recursive: true }).catch(() => {});
  }
  changed(job);
}

// ── the clip check: the world's USD, read by MuJoCo, reports every interpenetrating pair (cooker/usd_world.py clips) ──

interface ClipReport {
  tolerance_m?: number;
  /** every clip, classified: problems first */
  clips: Clip[];
  /** how many are problems (furniture into furniture, or deep into a wall) and how many expected (structure) */
  problems: number;
  expected: number;
  /** one line per problem (expected ones are only counted here) */
  warnings: string[];
}

/** what the item endpoints answer: the problems in full, the expected ones counted */
const clipSummary = ({ clips, problems, expected, warnings }: ClipReport) => ({
  warnings,
  clips: clips.filter((c) => c.severity === "problem"),
  problems,
  expected,
});

// what things stand on, not what clips: slabs, and hills (an item's base dips into rising terrain, like a planted tree)
const SUPPORT_KINDS = new Set(["slab", "hill"]);

/** the prims (under the world's root) whose collision shapes are each one item's, for the clip check */
function clipOwners(project: Project, assetsById: Record<string, MeshAsset>) {
  const owners: Record<
    string,
    { key: string; name: string; kind: string | null; support?: boolean }
  > = {};
  const keyed = keyedProject(project);
  const imports = new Map((keyed.usdImports ?? []).map((i) => [i.id, i]));
  for (const body of buildWorld(keyed, assetsById).bodies) {
    const item = keyed.items.find((i) => i.id === body.itemId);
    if (item?.kind === "usd") {
      const imported = imports.get(item.params.import);
      if (imported) {
        owners[`${imported.name}/${item.params.prim}`] = {
          key: body.name,
          name: body.label,
          kind: "usd",
        };
      }
      continue;
    }
    owners[`Geometry/${body.name}`] = {
      key: body.name,
      name: body.label,
      kind: body.kind,
      ...(SUPPORT_KINDS.has(body.kind) ? { support: true } : {}),
    };
  }
  return owners;
}

// one check at a time; requests arriving meanwhile share the next run, on the newest world asked about
let clipsRunning = false;
let clipsNext:
  | { project: Project; tolerance: number; waiters: ((report: ClipReport) => void)[] }
  | null = null;

function clipCheck(project: Project, tolerance = 0.02): Promise<ClipReport> {
  return new Promise((resolve) => {
    clipsNext = { project, tolerance, waiters: [...(clipsNext?.waiters ?? []), resolve] };
    if (!clipsRunning) runClipChecks();
  });
}

async function runClipChecks() {
  clipsRunning = true;
  while (clipsNext) {
    const { project, tolerance, waiters } = clipsNext;
    clipsNext = null;
    const report = await checkClipsNow(project, tolerance);
    for (const waiter of waiters) waiter(report);
  }
  clipsRunning = false;
}

async function checkClipsNow(project: Project, tolerance: number): Promise<ClipReport> {
  try {
    const { list } = await assets();
    const owners = clipOwners(project, Object.fromEntries(list.map((a) => [a.id, a])));
    const raw = await store.scratch(
      project,
      (scene) =>
        store.checker.request<{ tolerance_m: number; clips: RawClip[] }>("clips", {
          scene,
          owners,
          tolerance,
        }),
    );
    const clips = classifyClips(project, raw.clips);
    const problems = clips.filter((c) => c.severity === "problem");
    return {
      tolerance_m: raw.tolerance_m,
      clips,
      problems: problems.length,
      expected: clips.length - problems.length,
      warnings: problems.map((c) => c.message),
    };
  } catch (error) {
    return {
      clips: [],
      problems: 0,
      expected: 0,
      warnings: [`the clip check failed: ${(error as Error).message ?? error}`],
    };
  }
}

// ── routes ──

const safeName = (name: string) => packageName(decodeURIComponent(name));

/** save a world (as USD); `api` saves (agents) are also pushed to the open pages, which show them live */
async function saveProject(unkeyed: Project, source: Source = "api", linked = true) {
  const project = keyedProject(withSpawnItems(unkeyed));
  const name = packageName(project.name);
  const previous = await store.load(name);
  const before = previous ? JSON.stringify(previous, null, 2) : null;
  const file = await store.save(project);
  await remember(name, JSON.stringify(project, null, 2), source, before);
  if (linked) await saveLinked(name, project);
  if (source !== "page") await tellPages("changed", { name });
  return file;
}

/** a world opened from (or saved as) a file elsewhere keeps writing there: a .usdz, or a .usda with its files beside it */
async function saveLinked(name: string, project: Project): Promise<string | null> {
  const linked = (await linkedFiles())[name];
  if (!linked || !/\.usd[az]?$/i.test(linked)) return null;
  const dir = linked.replace(/\/[^/]*$/, "");
  const file = linked.slice(dir.length + 1);
  await store.export(
    project,
    linked.toLowerCase().endsWith(".usdz") ? linked : dir,
    linked.toLowerCase().endsWith(".usdz") ? "usdz" : "dir",
    file,
  );
  return linked;
}

// ── live pages: Desktop relays an event to every open World Builder page (dimos-react's useBackendEvents) ──

async function tellPages(topic: string, body: unknown): Promise<boolean> {
  const appName = encodeURIComponent(app.name ?? "dim-world-builder");
  return await fetch(`${desktopUrl}/gateways/desktop/ui/apps/${appName}/frontend/${topic}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  }).then(async (r) => (await r.body?.cancel(), r.ok)).catch(() => false);
}

// ── history: each world's last saved versions as project JSON, to see and revert changes (the world itself is its scene.usda) ──

type Source = "api" | "page" | "undo";
const HISTORY_KEEP = 50;
const historyDir = (name: string) => `${dataDir}/history/${name}`;

async function versions(name: string): Promise<{ version: string; at: string; source: string }[]> {
  const found: string[] = [];
  try {
    for await (const entry of Deno.readDir(historyDir(name))) {
      if (entry.name.endsWith(".json")) found.push(entry.name.replace(/\.json$/, ""));
    }
  } catch {
    // none yet
  }
  // newest first; a version is <epoch ms>_<source>
  return found.sort().reverse().map((version) => {
    const [ms, source] = version.split("_");
    return { version, at: new Date(Number(ms)).toISOString(), source };
  });
}

/** keep a version (unless it's the newest one again); a world's first version also keeps what it replaced */
async function remember(name: string, text: string, source: Source, before: string | null) {
  await Deno.mkdir(historyDir(name), { recursive: true });
  const kept = await versions(name);
  const newest = kept[0] && await Deno.readTextFile(`${historyDir(name)}/${kept[0].version}.json`);
  if (newest === text) return;
  const now = Date.now();
  if (!kept.length && before && before !== text) {
    await Deno.writeTextFile(`${historyDir(name)}/${now - 1}_before.json`, before);
  }
  await Deno.writeTextFile(`${historyDir(name)}/${now}_${source}.json`, text);
  for (const old of (await versions(name)).slice(HISTORY_KEEP)) {
    await Deno.remove(`${historyDir(name)}/${old.version}.json`).catch(() => {});
  }
}

// ── opening a world from anywhere: a USD file, a folder holding scene.usda, or an old project .json / scene.json ──

// a world opened from (or saved as) a file keeps saving to that file too: saved name -> its path
const linksFile = `${dataDir}/linked_files.json`;
// the world POST api/open opened last, and when
const lastOpenedFile = `${dataDir}/last_opened.json`;
const linkedFiles = () => readJson<Record<string, string>>(linksFile, {});

const USD_FILE = /\.(usd|usda|usdc|usdz)$/i;

/** the editor's project inside some JSON: an old project file, or an old export's scene.json (extensions.dim_world_builder) */
function projectIn(value: unknown): Project | null {
  const candidate = value as {
    format?: string;
    extensions?: Record<string, { project?: Project }>;
  } | null;
  if (candidate?.format === "dim-world-builder.project.v1") {
    return candidate as Project;
  }
  const project = candidate?.extensions?.dim_world_builder?.project;
  return project?.format === "dim-world-builder.project.v1" ? project : null;
}

/** read a world from a path; `linkable` is the file to keep saving into (a USD world World Builder wrote) */
async function projectFromPath(
  given: string,
): Promise<{ project: Project; linkable: string | null }> {
  let path = given.replace(/^~(?=$|\/)/, home);
  if ((await Deno.stat(path)).isDirectory) {
    const inside = [
      `${path}/scene.usda`,
      `${path}/scene.usdc`,
      `${path}/scene.usd`,
      `${path}/scene.json`,
    ];
    const found = (await Promise.all(inside.map((f) => Deno.stat(f).then(() => f, () => null))))
      .find(Boolean);
    if (!found) throw new Error(`${path} has no scene.usda (not a USD world folder)`);
    path = found;
  }
  if (USD_FILE.test(path)) {
    const real = await Deno.realPath(path);
    const stem = real.split("/").pop()!.replace(USD_FILE, "");
    const folder = real.split("/").slice(-2, -1)[0] ?? "world";
    const { project, ours } = await store.read(real, packageName(stem === "scene" ? folder : stem));
    return { project, linkable: ours ? real : null };
  }
  // an old JSON world: converted (saved as USD from here on), not linked
  const project = projectIn(JSON.parse(await Deno.readTextFile(path)));
  if (!project) {
    throw new Error(`${path} isn't a USD file, a USD world folder, or an old World Builder .json`);
  }
  return { project, linkable: null };
}

/** save an opened world among the saved ones without clobbering a different saved world of the same name */
async function adopt(project: Project, source: string | null): Promise<string> {
  const links = await linkedFiles();
  const base = packageName(project.name);
  let name = base;
  const same = JSON.stringify(keyedProject({ ...project, name: base }));
  for (let n = 2;; n++) {
    const saved = await store.load(name);
    // free, this same file opened again, or a world identical to it (an export of a saved world): reuse the name
    if (
      !saved || (source && links[name] === source) ||
      JSON.stringify(keyedProject({ ...saved, name: base })) === same
    ) break;
    name = `${base}_${n}`;
  }
  project.name = name;
  if (source) links[name] = source;
  else delete links[name]; // a stale link of a deleted world, or one opened as a copy
  await Deno.writeTextFile(linksFile, JSON.stringify(links, null, 2));
  // the file it came from isn't written back until the world changes
  await saveProject(project, "api", false);
  return name;
}

// ── importing USD files: a copy in the app's data, its prims offered as items (a big scene takes a while) ──

interface UsdImportJob {
  id: string;
  state: "running" | "done" | "failed";
  stage: string;
  result?: { import: ImportMeta & { id: string } };
}
const usdJobs = new Map<string, UsdImportJob>();

function startUsdImport(source: string, name: string, upload?: string): UsdImportJob {
  const id = newImportId(name);
  const job: UsdImportJob = { id, state: "running", stage: "copying and reading the file" };
  usdJobs.set(id, job);
  store.prepareImport(id, source, [], Boolean(upload)).then((meta) => {
    job.result = { import: { ...meta, id } };
    job.state = "done";
    job.stage = `${meta.prims.length} prims`;
  }).catch((error) => {
    job.state = "failed";
    job.stage = (error as Error).message ?? String(error);
  }).finally(() => {
    changed(job);
    if (upload) Deno.remove(upload, { recursive: true }).catch(() => {});
  });
  return job;
}

/** the import's prims as items of a world, on its active floor */
function withImport(
  project: Project,
  id: string,
  meta: ImportMeta,
): { project: Project; added: string[] } {
  const floor = project.floors.find((f) => f.id === project.activeFloor) ?? project.floors[0];
  const { record, items } = importItems(id, meta, floor.id, floor.elevation, newItemId);
  return {
    project: {
      ...project,
      usdImports: [...(project.usdImports ?? []), record],
      items: [...project.items, ...items],
    },
    added: items.map((i) => i.id),
  };
}

/** show a saved world to the user: open World Builder at it (Desktop's window) and switch any page already open */
async function showWorld(name: string, focus: boolean) {
  const post = (path: string, body: unknown) =>
    fetch(`${desktopUrl}${path}`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    }).then(async (r) => ({ ok: r.ok, status: r.status, text: await r.text() }))
      .catch((error) => ({ ok: false, status: 0, text: String(error) }));
  const appName = app.name ?? "dim-world-builder";
  await post(
    `/gateways/desktop/ui/apps/${encodeURIComponent(appName)}/frontend/open`,
    { name },
  );
  if (!focus) {
    return {
      shown: false,
      note: "show: false: only World Builder pages already open switch to it",
    };
  }
  const opened = await post(
    `/gateways/desktop/ui/apps/${encodeURIComponent(appName)}/open`,
    { path: `?open=${encodeURIComponent(name)}` },
  );
  return opened.ok ? { shown: true } : {
    shown: false,
    note: opened.status === 409 ? "no Desktop window is open" : opened.text.slice(0, 300),
  };
}

// ── the selection: the page that changed it last reports it; agents read it ──

let selection: { world: string | null; ids: string[]; items: Item[]; updatedAt: string | null } = {
  world: null,
  ids: [],
  items: [],
  updatedAt: null,
};

// the camera of the page moved last: { world, position, target, fov }
let camera:
  | { world: string | null; position: Vec3; target: Vec3; fov: number; updatedAt: string }
  | null = null;

/** the selected items as the page has them (unsaved edits included), else as saved */
async function selectedItems() {
  const saved = selection.world ? await store.load(safeName(selection.world)) : null;
  return selection.ids.flatMap((id) => {
    const item = selection.items.find((i) => i.id === id) ?? saved?.items.find((i) => i.id === id);
    if (!item) return [];
    const { key, name, kind, floor, position, rotation, scale, params, notes } = item;
    return [{ id, key, name, kind, floor, position, rotation, scale, params, notes }];
  });
}

/** an image's type from its first bytes: JPEG or PNG only */
function imageType(bytes: Uint8Array): "jpg" | "png" | null {
  if (bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "jpg";
  if ([0x89, 0x50, 0x4e, 0x47].every((b, i) => bytes[i] === b)) return "png";
  return null;
}

/** what's wrong with an image item, if anything */
function imageProblem(item: Partial<Item>): string | null {
  if (item.kind !== "image") return null;
  const p = item.params as Partial<ImageParams> | undefined;
  if (typeof p?.src !== "string" || !p.src) {
    return "an image item needs params.src (POST api/images returns it)";
  }
  if (!(Number(p.width) > 0) || !(Number(p.height) > 0)) {
    return "an image item needs params.width and params.height in meters";
  }
  return null;
}

/** fill in what a caller may leave out of an item: an id, a name, the floor, a pose */
function completeItem(item: Partial<Item>, floor: string): Item {
  return {
    id: crypto.randomUUID().replace(/-/g, "").slice(0, 12),
    name: item.name ?? item.kind ?? "item",
    floor: item.floor ?? floor,
    position: item.position ?? [0, 0, 0],
    rotation: item.rotation ?? [0, 0, 0, 1],
    scale: item.scale ?? [1, 1, 1],
    ...item,
  } as Item;
}

async function api(request: Request, url: URL): Promise<Response | null> {
  await migrated;
  const path = url.pathname;
  const route = `${request.method} ${path}`;
  if (route === "GET /api/library") {
    return json((await assets()).list);
  }
  if (route === "GET /api/projects") {
    return json({ projects: await store.names() });
  }
  if (path.startsWith("/api/internal/projects/")) {
    const file = store.file(safeName(path.slice("/api/internal/projects/".length)));
    if (request.method === "GET") {
      const name = safeName(path.slice("/api/internal/projects/".length));
      const project = await store.load(name);
      if (!project) return json({ error: "no such project" }, 404);
      // the version the page edits from, sent back with its saves
      const response = json(project);
      response.headers.set("x-world-version", (await versions(name))[0]?.version ?? "");
      return response;
    }
    if (request.method === "PUT") {
      const name = safeName(path.slice("/api/internal/projects/".length));
      const page = await request.json() as Project;
      const base = url.searchParams.get("base");
      const latest = (await versions(name))[0];
      let project = page;
      let merged = false;
      if (latest && base !== latest.version) {
        // the world changed since the version this page edited: never write over that, merge the page's edits into it
        // loaded before the world had a history ("" base): it loaded what the history kept as "before"
        const baseVersion = base === "" ? (await versions(name)).at(-1)?.version : base;
        const baseProject = baseVersion && (base || baseVersion.endsWith("_before"))
          ? await readJson<Project | null>(`${historyDir(name)}/${baseVersion}.json`, null)
          : null;
        const current = await store.load(name);
        if (!current || (!baseProject && (base || latest.source !== "page"))) {
          return json({
            error: `${name} changed since this page loaded it (${latest.source}, ${latest.at})`,
            version: latest.version,
          }, 409);
        }
        // a page from before versions existed, after only page saves: as before, the page's world is the world
        if (baseProject) {
          project = mergeEdits(baseProject, page, current);
          merged = true;
        }
      }
      const previous = await store.load(name);
      await store.save({ ...project, name });
      await remember(
        name,
        JSON.stringify(keyedProject({ ...project, name }), null, 2),
        "page",
        previous ? JSON.stringify(previous, null, 2) : null,
      );
      const linked = await saveLinked(name, keyedProject({ ...project, name }));
      // other pages showing it take the merge too
      if (merged) await tellPages("changed", { name });
      return json({
        saved: file,
        version: (await versions(name))[0]?.version ?? "",
        ...(merged ? { merged: project } : {}),
        ...(linked ? { alsoSaved: linked } : {}),
      });
    }
  }
  if (route === "POST /api/open") {
    const body = await request.json() as {
      name?: string;
      path?: string;
      project?: unknown;
      show?: boolean;
    };
    let name: string;
    let file: string | null = null;
    try {
      if (body.path) {
        const { project, linkable } = await projectFromPath(body.path);
        file = linkable;
        name = await adopt(project, linkable);
      } else if (body.project) {
        const project = projectIn(body.project);
        if (!project) {
          return json({
            error: "project isn't a World Builder project or an export's scene.json",
          }, 400);
        }
        name = await adopt(project, null);
      } else {
        name = safeName(body.name ?? "");
        if (!await store.exists(name)) throw new Deno.errors.NotFound(name);
      }
    } catch (error) {
      return json({
        error: error instanceof Deno.errors.NotFound
          ? `not found: ${body.path ?? body.name}`
          : (error as Error).message ?? String(error),
      }, 404);
    }
    const project = await store.load(name);
    // what a page that loads later shows (Desktop's links name the app, not the world)
    await Deno.writeTextFile(lastOpenedFile, JSON.stringify({ name, at: Date.now() })).catch(
      () => {},
    );
    return json({
      opened: name,
      items: project?.items.length ?? 0,
      ...(file ? { savesTo: file } : {}),
      ...await showWorld(name, body.show ?? true),
    });
  }
  if (route === "GET /api/project") {
    const project = await store.load(safeName(url.searchParams.get("name") ?? ""));
    return project ? json(project) : json({ error: "no such project" }, 404);
  }
  if (route === "POST /api/project") {
    const { project } = await request.json() as { project: Project };
    if (project?.format !== "dim-world-builder.project.v1") {
      return json({ error: "expected { project } in dim-world-builder.project.v1 format" }, 400);
    }
    const problem = (project.items ?? []).map(imageProblem).find(Boolean);
    if (problem) return json({ error: problem }, 400);
    await saveProject(project);
    return json({
      saved: packageName(project.name),
      items: project.items.length,
      ...clipSummary(await clipCheck(project)),
    });
  }
  if (route === "POST /api/project/items") {
    // add items (each a partial item: kind, params, name, position, ...) to a saved project
    const { name, items } = await request.json() as { name: string; items: Partial<Item>[] };
    const project = await store.load(safeName(name));
    if (!project) return json({ error: `no project ${name}` }, 404);
    const problem = (items ?? []).map(imageProblem).find(Boolean);
    if (problem) return json({ error: problem }, 400);
    const added = (items ?? []).map((item) => completeItem(item, project.activeFloor));
    project.items.push(...added);
    await saveProject(project);
    return json({
      added: added.map((i) => i.id),
      items: project.items.length,
      ...clipSummary(await clipCheck(project)),
    });
  }
  if (route === "PATCH /api/project/items") {
    // change items by id (or key): the fields given replace the item's; params merge into its params
    const { name, items } = await request.json() as { name: string; items: Partial<Item>[] };
    const project = await store.load(safeName(name ?? ""));
    if (!project) return json({ error: `no project ${name}` }, 404);
    const missing: string[] = [];
    let updated = 0;
    for (const change of items ?? []) {
      const ref = change.id ?? change.key;
      const index = project.items.findIndex((i) => i.id === ref || i.key === ref);
      if (index === -1) {
        missing.push(String(ref));
        continue;
      }
      const item = project.items[index];
      const { id: _id, kind: _kind, params, ...fields } = change;
      const next = {
        ...item,
        ...fields,
        ...(params ? { params: { ...item.params, ...params } } : {}),
      } as Item;
      const problem = imageProblem(next);
      if (problem) return json({ error: problem }, 400);
      project.items[index] = next;
      updated++;
    }
    if (updated) await saveProject(project);
    const report = updated
      ? clipSummary(await clipCheck(project))
      : { warnings: [], clips: [], problems: 0, expected: 0 };
    return json({ updated, missing, items: project.items.length, ...report });
  }
  if (route === "DELETE /api/project/items") {
    const { name, ids } = await request.json() as { name: string; ids: string[] };
    const project = await store.load(safeName(name ?? ""));
    if (!project) return json({ error: `no project ${name}` }, 404);
    const gone = new Set(ids ?? []);
    const before = project.items.length;
    project.items = project.items.filter((i) => !gone.has(i.id) && !gone.has(i.key ?? ""));
    const removed = before - project.items.length;
    if (removed) await saveProject(project);
    return json({ removed, items: project.items.length });
  }
  if (route === "GET /api/project/history") {
    const name = safeName(url.searchParams.get("name") ?? "");
    const list = await versions(name);
    const counted = await Promise.all(list.map(async (v) => ({
      ...v,
      items: (await readJson<Project | null>(`${historyDir(name)}/${v.version}.json`, null))?.items
        .length ?? 0,
    })));
    return json({ name, versions: counted });
  }
  if (route === "POST /api/project/undo") {
    // back to the version before the newest, or to a given one
    const { name, version } = await request.json() as { name: string; version?: string };
    const saved = safeName(name ?? "");
    const list = await versions(saved);
    const target = version ? list.find((v) => v.version === version) : list[1];
    if (!target) {
      return json(
        { error: version ? `no version ${version}` : `nothing to undo in ${saved}` },
        404,
      );
    }
    const project = await readJson<Project | null>(
      `${historyDir(saved)}/${target.version}.json`,
      null,
    );
    if (!project) return json({ error: `version ${target.version} is unreadable` }, 500);
    await saveProject({ ...project, name: saved }, "undo");
    return json({ restored: target.version, at: target.at, items: project.items.length });
  }
  if (route === "POST /api/generate") {
    const { kind, name, seed } = await request.json() as {
      kind: string;
      name?: string;
      seed?: number;
    };
    const library = (await assets()).list;
    const generators: Record<string, () => Project> = {
      playground: () => playground(library, seed ?? 7),
      test_course: () => testCourse(),
      clutter_yard: () => clutterYard(),
      empty: () => emptyProject(name ?? "untitled_world"),
    };
    const make = generators[kind];
    if (!make) {
      return json({ error: `kind must be one of ${Object.keys(generators).join(", ")}` }, 400);
    }
    const project = make();
    if (name) project.name = name;
    await saveProject(project);
    return json({
      saved: packageName(project.name),
      items: project.items.length,
      ...clipSummary(await clipCheck(project)),
    });
  }
  if (route === "POST /api/export") {
    const body = await request.json() as {
      project?: Project;
      name?: string;
      parentDir?: string;
      format?: "dir" | "usdz";
    };
    const project = body.project ?? await store.load(safeName(body.name ?? ""));
    if (!project) return json({ error: "give { project } or the { name } of a saved one" }, 400);
    const format = body.format === "usdz" ? "usdz" : "dir";
    const parent = (body.parentDir || `${home}/dimos_worlds`).replace(/^~(?=$|\/)/, home);
    const name = packageName(project.name);
    const out = format === "usdz" ? `${parent}/${name}.usdz` : `${parent}/${name}`;
    const result = await store.export(project, out, format, "scene.usda", true);
    if (body.project) await saveProject(project, "page");
    return json({ ...result, name, format, ...clipSummary(await clipCheck(project)) });
  }
  if (route === "POST /api/import-usd") {
    // a saved world gets a USD file's prims as items (waits for the import: a big scene takes tens of seconds)
    const body = await request.json() as { name?: string; path?: string };
    const project = await store.load(safeName(body.name ?? ""));
    if (!project) return json({ error: `no project ${body.name}` }, 404);
    if (!body.path) {
      return json({ error: "give { name, path } (a .usda/.usdc/.usdz/.usd file)" }, 400);
    }
    const source = body.path.replace(/^~(?=$|\/)/, home);
    const id = newImportId(source.split("/").pop()!.replace(USD_FILE, ""));
    let meta: ImportMeta;
    try {
      meta = await store.prepareImport(id, source);
    } catch (error) {
      return json({ error: (error as Error).message }, 400);
    }
    const { project: next, added } = withImport(project, id, meta);
    await saveProject(next);
    return json({
      import: id,
      added,
      items: next.items.length,
      ...clipSummary(await clipCheck(next)),
    });
  }
  if (route === "POST /api/gaps") {
    // structure (walls, floors, rooms...) that almost meets: openings narrower than the narrowest robot spawn volume
    const body = await request.json() as { name?: string; project?: Project; maxGap?: number };
    const project = body.project ?? await store.load(safeName(body.name ?? ""));
    if (!project) return json({ error: "give a saved world's { name } or a { project }" }, 400);
    const widths = project.items.flatMap((i) =>
      i.kind === "spawn" ? [Math.min(i.params.volume.size[0], i.params.volume.size[1])] : []
    );
    const reach = body.maxGap ?? (widths.length ? Math.min(...widths) : NaN);
    if (!(reach > 0)) {
      return json({
        error: "this world has no spawn points to size a gap by: give maxGap (meters)",
      }, 400);
    }
    const { list } = await assets();
    const owners = clipOwners(project, Object.fromEntries(list.map((a) => [a.id, a])));
    const raw = await store.scratch(
      project,
      (scene) =>
        store.checker.request<{ gaps: (RawClip & { gap_m: number })[] }>("clips", {
          scene,
          owners,
          reach,
        }),
    );
    const items = keyedProject(project).items;
    const byKey = new Map(items.map((i) => [i.key, i]));
    const gaps = raw.gaps.filter((g) =>
      isStructure(byKey.get(g.a.key), g.a.kind) && isStructure(byKey.get(g.b.key), g.b.kind)
    );
    return json({
      maxGap_m: reach,
      gaps,
      warnings: gaps.map((g) =>
        `GAP: ${g.a.name} (${g.a.key}) and ${g.b.name} (${g.b.key}) are ${
          Math.round(g.gap_m * 1000)
        } mm apart at [${g.at}]`
      ),
    });
  }
  if (route === "POST /api/convert") {
    // a mesh file on this machine cooked into an asset (Z up, on the floor, convex hulls, detail levels): waits for it
    const body = await request.json() as { path?: string; name?: string; height?: number };
    if (!body.path) return json({ error: "give { path } (a .glb, .gltf or .obj)" }, 400);
    const source = body.path.replace(/^~(?=$|\/)/, home);
    const name = body.name || source.split("/").pop()!.replace(/\.[^.]+$/, "");
    const id = `${packageName(name).slice(0, 24)}_${crypto.randomUUID().slice(0, 6)}`;
    await Deno.mkdir(`${dataDir}/uploads`, { recursive: true });
    const input = `${dataDir}/uploads/${id}.${source.split(".").pop()}`;
    await Deno.copyFile(source, input);
    const job: CookJob = { id, name, state: "running", stage: "starting", progress: 0, log: [] };
    jobs.set(id, job);
    await cook(job, input, body.height ?? null).catch((error) => {
      job.state = "failed";
      job.stage = String(error);
    });
    return job.state === "done"
      ? json({ asset: job.asset })
      : json({ error: job.stage, log: job.log.slice(-12) }, 422);
  }
  if (route === "POST /api/bake") {
    // an imported asset's detail levels made again (after its visual.glb changed): cooker/levels.py
    const body = await request.json() as { asset?: string };
    const folder = `${importsDir}/${(body.asset ?? "").replace(/[^A-Za-z0-9_.-]/g, "")}`;
    if (!body.asset || !await Deno.stat(`${folder}/visual.glb`).then(() => true, () => false)) {
      return json({
        error: `no imported asset ${body.asset} (the library's own assets are baked in the repo)`,
      }, 404);
    }
    const output = await new Deno.Command(uvBinary(), {
      args: ["run", "--frozen", "--project", cookerDir, "python", `${cookerDir}/levels.py`, folder],
      env: { UV_PROJECT_ENVIRONMENT: `${dataDir}/cooker-venv` },
      stdout: "piped",
      stderr: "piped",
    }).output();
    if (!output.success) return json({ error: "baking failed" }, 500);
    return json({
      levels: (await readJson<MeshAsset | null>(`${folder}/meta.json`, null))?.levels ?? [],
    });
  }
  if (route === "GET /api/project/clips") {
    const name = safeName(url.searchParams.get("name") ?? "");
    const project = await store.load(name);
    if (!project) return json({ error: `no project ${name}` }, 404);
    const tolerance = Number(url.searchParams.get("tolerance")) || 0.02;
    return json({ name, ...await clipCheck(project, tolerance) });
  }
  if (route === "POST /api/splines/build" || route === "POST /api/splines/check") {
    const body = await request.json() as { splines?: Record<string, unknown>; levels?: string[]; log?: boolean };
    if (!body.splines) return json({ error: "give { splines: <network spec> }" }, 400);
    const check = route.endsWith("/check");
    const args = check ? ["check"] : ["build", ...(body.log === false ? ["--no-log"] : [])];
    if (body.levels?.length) args.push("--levels", body.levels.join(","));
    const r = await splineCli(args, body.splines);
    if (!r.ok) return json({ error: `the spline builder failed: ${r.error}` }, 500);
    return json(check ? r.value : { ...(r.value as Record<string, unknown>), materials: await splineMaterials() });
  }
  if (route === "POST /api/splines/usd") {
    const body = await request.json() as { splines?: Record<string, unknown>; path?: string };
    if (!body.splines || !body.path) return json({ error: "give { splines, path }" }, 400);
    await Deno.mkdir(dataDir, { recursive: true });
    const mats = `${dataDir}/spline-materials-${crypto.randomUUID()}.json`;
    await Deno.writeTextFile(mats, JSON.stringify(await splineMaterials(true)));
    try {
      const r = await splineCli(["usd", body.path, "--materials", mats], body.splines);
      if (!r.ok) return json({ error: `the spline builder failed: ${r.error}` }, 500);
      return json(r.value);
    } finally {
      await Deno.remove(mats).catch(() => {});
    }
  }
  if (route === "POST /api/check") {
    // a saved world by name, or a project as the page has it right now
    const body = await request.json() as { project?: Project; name?: string; tolerance?: number };
    const project = body.project ?? await store.load(safeName(body.name ?? ""));
    if (!project) return json({ error: "give a saved world's { name } or a { project }" }, 400);
    return json(await clipCheck(project, body.tolerance ?? 0.02));
  }
  if (route === "GET /api/selection") {
    return json({
      world: selection.world ? safeName(selection.world) : null,
      items: await selectedItems(),
      updatedAt: selection.updatedAt,
    });
  }
  if (route === "POST /api/internal/selection") {
    const body = await request.json() as { world?: string; ids?: string[]; items?: Item[] };
    selection = {
      world: body.world || null,
      ids: Array.isArray(body.ids) ? body.ids.map(String) : [],
      items: Array.isArray(body.items) ? body.items : [],
      updatedAt: new Date().toISOString(),
    };
    return json({ selected: selection.ids.length });
  }
  if (route === "POST /api/internal/camera") {
    const body = await request.json() as { world?: string; eye: Vec3; target: Vec3; fov: number };
    camera = {
      world: body.world ? safeName(body.world) : null,
      position: body.eye,
      target: body.target,
      fov: body.fov,
      updatedAt: new Date().toISOString(),
    };
    return json({ ok: true });
  }
  if (route === "GET /api/camera") {
    return camera
      ? json(camera)
      : json({ error: "no World Builder page has reported a view yet" }, 404);
  }
  if (route === "POST /api/camera") {
    const body = await request.json() as {
      position?: Vec3;
      target?: Vec3;
      fov?: number;
      item_id?: string;
    };
    if (!body.position && !body.target && !body.item_id) {
      return json({ error: "give position, target and/or item_id" }, 400);
    }
    return json({ sent: await tellPages("camera", body) });
  }
  if (route === "POST /api/pages/reload") {
    const body = await request.json().catch(() => ({})) as { world?: string };
    return json({
      sent: await tellPages("reload", body.world ? { world: safeName(body.world) } : {}),
    });
  }
  if (route === "POST /api/highlight") {
    const body = await request.json() as { ids?: string[]; seconds?: number };
    if (!Array.isArray(body.ids) || !body.ids.length) return json({ error: "give ids" }, 400);
    const seconds = Math.min(30, Math.max(0.5, Number(body.seconds) || 3));
    return json({ sent: await tellPages("highlight", { ids: body.ids.map(String), seconds }) });
  }
  if (route === "POST /api/images") {
    const bytes = new Uint8Array(await request.arrayBuffer());
    const extension = imageType(bytes);
    if (!extension) return json({ error: "the body must be a JPEG or PNG image" }, 415);
    const name = url.searchParams.get("name") || "image";
    const id = `${packageName(name).slice(0, 24)}_${crypto.randomUUID().slice(0, 6)}`;
    await Deno.mkdir(imagesDir, { recursive: true });
    await Deno.writeFile(`${imagesDir}/${id}.${extension}`, bytes);
    return json({ id, src: `files/images/${id}.${extension}` });
  }
  if (route === "GET /api/views") {
    const project = await store.load(safeName(url.searchParams.get("name") ?? ""));
    return project
      ? json({ views: keyedProject(project).views ?? [] })
      : json({ error: "no such project" }, 404);
  }
  if (route === "POST /api/views") {
    // remember a view (by name; its key comes from the name) in a saved world, replacing one with the same key
    const { name, view } = await request.json() as {
      name: string;
      view: { name: string; eye: Vec3; target: Vec3; fov?: number; key?: string };
    };
    const project = await store.load(safeName(name ?? ""));
    if (!project) return json({ error: `no project ${name}` }, 404);
    if (!view?.name || !Array.isArray(view.eye) || !Array.isArray(view.target)) {
      return json(
        { error: "give { name, view: { name, eye: [x,y,z], target: [x,y,z], fov? } }" },
        400,
      );
    }
    const key = view.key || slug(view.name).replace(/^item_/, "view_");
    const saved = { key, name: view.name, eye: view.eye, target: view.target, fov: view.fov ?? 50 };
    project.views = [...(project.views ?? []).filter((v) => v.key !== key), saved];
    await saveProject(project);
    return json({ saved: key, views: project.views.length });
  }
  if (route === "POST /api/views/remove") {
    const { name, view } = await request.json() as { name: string; view: string };
    const project = await store.load(safeName(name ?? ""));
    if (!project) return json({ error: `no project ${name}` }, 404);
    const before = project.views?.length ?? 0;
    project.views = (project.views ?? []).filter((v) => v.key !== view);
    await saveProject(project);
    return json({ removed: before - project.views.length });
  }
  if (route === "GET /api/views/image") {
    // the world as exported, seen from a remembered view: MuJoCo renders it (the same cameras the sim has)
    const name = url.searchParams.get("name") ?? "";
    const key = url.searchParams.get("view") ?? "";
    const project = await store.load(safeName(name));
    if (!project) return json({ error: `no project ${name}` }, 404);
    if (!(keyedProject(project).views ?? []).some((v) => v.key === key)) {
      return json({ error: `no view ${key} (GET api/views lists them)` }, 404);
    }
    const size = (param: string, fallback: number) =>
      Math.max(16, Math.min(1920, Number(url.searchParams.get(param)) || fallback));
    await Deno.mkdir(`${dataDir}/renders`, { recursive: true });
    const out = `${dataDir}/renders/${safeName(name)}_${key}.png`;
    try {
      await store.scratch(project, (scene) =>
        store.checker.request("render_view", {
          scene,
          camera: key,
          width: size("width", 960),
          height: size("height", 540),
          out,
        }));
    } catch (error) {
      return json({ error: "render failed", detail: (error as Error).message }, 500);
    }
    return new Response(await Deno.readFile(out), { headers: { "content-type": "image/png" } });
  }
  if (route === "GET /api/internal/dirs") {
    const requested = (url.searchParams.get("path") || home).replace(
      /^~(?=$|\/)/,
      home,
    );
    const dirs: string[] = [];
    const files: string[] = [];
    try {
      for await (const entry of Deno.readDir(requested)) {
        if (entry.name.startsWith(".")) continue;
        if (entry.isDirectory) dirs.push(entry.name);
        else if (USD_FILE.test(entry.name) || entry.name.endsWith(".json")) files.push(entry.name);
      }
    } catch (error) {
      return json({
        path: requested,
        error: String(error),
        dirs: [],
        files: [],
      });
    }
    // exported worlds: folders with a scene.usda, which open like a file
    const worlds = (await Promise.all(
      dirs.map((d) => Deno.stat(`${requested}/${d}/scene.usda`).then(() => d, () => null)),
    )).filter((d): d is string => !!d).sort();
    const parent = requested.replace(/\/[^/]+\/?$/, "") || "/";
    return json({
      path: requested,
      parent,
      home,
      dirs: dirs.sort(),
      files: files.sort(),
      worlds,
    });
  }
  if (route === "POST /api/internal/save-as" || route === "POST /api/save-as") {
    const body = await request.json() as { project?: Project; name?: string; path?: string };
    const project = body.project ?? (body.name ? await store.load(safeName(body.name)) : null);
    if (!project?.format || !body.path) {
      return json({ error: "give { name (a saved world) or project, path }" }, 400);
    }
    let path = body.path.replace(/^~(?=$|\/)/, home);
    if (await Deno.stat(path).then((s) => s.isDirectory, () => false)) {
      path = `${path.replace(/\/$/, "")}/${packageName(project.name)}.usda`;
    }
    if (!/\.usd[az]$/i.test(path)) path = `${path.replace(/\.(json|usd|usdc)$/i, "")}.usda`;
    // never write over a file World Builder didn't write
    if (await Deno.stat(path).then(() => true, () => false)) {
      const theirs = await store.worker.request<{ project: unknown }>("inspect", { path })
        .then((found) => found.project === null, () => true);
      if (theirs) return json({ error: `${path} exists and isn't a World Builder world` }, 409);
    }
    const links = await linkedFiles();
    const name = packageName(project.name);
    links[name] = path;
    await Deno.writeTextFile(linksFile, JSON.stringify(links, null, 2));
    try {
      await saveProject(project, "page");
    } catch (error) {
      return json({ error: (error as Error).message }, 400);
    }
    links[name] = await Deno.realPath(path);
    await Deno.writeTextFile(linksFile, JSON.stringify(links, null, 2));
    return json({ saved: links[name] });
  }
  if (route === "POST /api/internal/render") {
    // the saved world's USD from the page's camera, drawn by usdcam and published as that page's video (its view)
    const body = await request.json() as {
      name?: string;
      view?: string;
      eye?: number[];
      target?: number[];
      fov?: number;
      width?: number;
      height?: number;
    };
    const name = safeName(body.name ?? "");
    const view = safeName(body.view ?? "");
    if (!await store.exists(name) || !view || !body.eye || !body.target) {
      return json(
        { error: "give { name (a saved world), view, eye, target, fov, width, height }" },
        400,
      );
    }
    if (!renderStream) {
      return json(
        { error: "no zenoh-deno (--zenoh-deno): the frames have no way to the page" },
        503,
      );
    }
    // H.264 takes even sizes
    const width = Math.max(2, Math.round((body.width ?? 640) / 2) * 2);
    const height = Math.max(2, Math.round((body.height ?? 480) / 2) * 2);
    try {
      const rgb = await rustRender.render({
        scene: store.file(name),
        eye: body.eye,
        target: body.target,
        fov: body.fov ?? 60,
        width,
        height,
      });
      await renderStream.publish(view, rgb, width, height);
      return json({ key: renderKey(view), width, height });
    } catch (error) {
      return json({ error: (error as Error).message }, 500);
    }
  }
  if (route === "POST /api/internal/import-usd") {
    const kind = request.headers.get("content-type") ?? "";
    if (kind.includes("application/json")) {
      const { path: given } = await request.json() as { path?: string };
      if (!given) return json({ error: "give { path }" }, 400);
      const source = given.replace(/^~(?=$|\/)/, home);
      const job = startUsdImport(source, source.split("/").pop()!.replace(USD_FILE, ""));
      return json({ job: job.id });
    }
    // an uploaded file (self-contained: a .usdz, or a .usda/.usdc that references nothing)
    const extension = (url.searchParams.get("ext") || "usdz").replace(/[^a-z]/g, "");
    const name = url.searchParams.get("name") || "imported";
    const folder = await Deno.makeTempDir({ prefix: "dwb-upload-" });
    const input = `${folder}/${packageName(name)}.${extension}`;
    await Deno.writeFile(input, new Uint8Array(await request.arrayBuffer()));
    const job = startUsdImport(input, name, folder);
    return json({ job: job.id });
  }
  if (request.method === "GET" && path.startsWith("/api/internal/import-usd/")) {
    const job = usdJobs.get(path.slice("/api/internal/import-usd/".length));
    return job
      ? json(await jobAfter(job, url.searchParams.get("after")))
      : json({ error: "no such job" }, 404);
  }
  if (route === "GET /api/internal/last-opened") {
    return json(await readJson<{ name?: string; at?: number }>(lastOpenedFile, {}));
  }
  if (route === "GET /api/internal/linked") {
    return json(await linkedFiles());
  }
  if (route === "POST /api/internal/import") {
    const name = url.searchParams.get("name") || "imported";
    const extension = (url.searchParams.get("ext") || "glb").replace(/[^a-z]/g, "");
    const height = Number(url.searchParams.get("height")) || null;
    const id = `${packageName(name).slice(0, 24)}_${crypto.randomUUID().slice(0, 6)}`;
    await Deno.mkdir(`${dataDir}/uploads`, { recursive: true });
    const input = `${dataDir}/uploads/${id}.${extension}`;
    await Deno.writeFile(input, new Uint8Array(await request.arrayBuffer()));
    const job: CookJob = { id, name, state: "running", stage: "starting", progress: 0, log: [] };
    jobs.set(id, job);
    cook(job, input, height).catch((error) => {
      job.state = "failed";
      job.stage = String(error);
      changed(job);
    });
    return json({ job: id });
  }
  if (request.method === "GET" && path.startsWith("/api/internal/import/")) {
    const job = jobs.get(path.slice("/api/internal/import/".length));
    if (!job) return json({ error: "no such job" }, 404);
    const seen = await jobAfter(job, url.searchParams.get("after"));
    return json({ ...seen, log: job.log.slice(-12) });
  }
  return path.startsWith("/api/") ? json({ error: `no ${route}` }, 404) : null;
}

// ── files: the page (vite's build) and mesh assets ──

const types: Record<string, string> = {
  html: "text/html; charset=utf-8",
  js: "text/javascript",
  css: "text/css",
  svg: "image/svg+xml",
  json: "application/json",
  png: "image/png",
  jpg: "image/jpeg",
  glb: "model/gltf-binary",
  obj: "text/plain",
  woff2: "font/woff2",
};

async function file(dir: string, path: string): Promise<Response> {
  const clean = path.split("/").filter((part) => part && part !== "..").join("/") || "index.html";
  try {
    const handle = await Deno.open(`${dir}/${clean}`);
    return new Response(handle.readable, {
      headers: {
        "content-type": types[clean.split(".").pop() ?? ""] ?? "application/octet-stream",
      },
    });
  } catch {
    return new Response("not found", { status: 404 });
  }
}

// changes to saved worlds run one at a time: a read-change-write never interleaves with another (a page's autosave)
let writing: Promise<unknown> = Promise.resolve();
const changesWorlds =
  /^(PUT|POST|PATCH|DELETE) \/api\/(internal\/projects\/|project\b|views\b|generate$|open$|internal\/save-as$|save-as$|import-usd$|export$)/;

async function serve(request: Request): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname;
  try {
    const answer = changesWorlds.test(`${request.method} ${path}`)
      ? await (writing = writing.catch(() => {}).then(() => api(request, url))) as Response | null
      : await api(request, url);
    if (answer) return answer;
    if (path.startsWith("/files/spline-materials/")) {
      return await file(splineMaterialsDir, path.slice("/files/spline-materials/".length));
    }
    if (path.startsWith("/files/library/")) {
      return await file(libraryDir, path.slice("/files/library/".length));
    }
    if (path.startsWith("/files/imports/")) {
      return await file(importsDir, path.slice("/files/imports/".length));
    }
    if (path.startsWith("/files/models/")) {
      return await file(modelsDir, path.slice("/files/models/".length));
    }
    const colliders = path.match(/^\/files\/usd\/([^/]+)\/collision\.glb$/);
    if (colliders) {
      const id = decodeURIComponent(colliders[1]);
      if (id.includes("..")) return new Response("not found", { status: 404 });
      await store.importColliders(id);
    }
    if (path.startsWith("/files/usd/")) {
      return await file(store.importsDir, path.slice("/files/usd/".length));
    }
    if (path.startsWith("/files/images/")) {
      return await file(imagesDir, path.slice("/files/images/".length));
    }
    if (path.startsWith("/files/apriltags/")) {
      return await file(`${root}/assets/apriltags`, path.slice("/files/apriltags/".length));
    }
    if (path.startsWith("/files/robots/")) {
      return await file(`${root}/assets/robots`, path.slice("/files/robots/".length));
    }
    return await file(frontend, path);
  } catch (error) {
    return json({ error: String(error) }, 500);
  }
}

for (const signal of ["SIGTERM", "SIGINT"] as const) {
  Deno.addSignalListener(signal, () => Deno.exit(0));
}

if (app.socket) {
  try {
    Deno.removeSync(app.socket);
  } catch {
    // not there
  }
  Deno.serve({
    path: app.socket,
    transport: "unix",
    onListen: () => console.error(`listening on ${app.socket}`),
  }, serve);
} else {
  // outside Desktop: `deno task serve` serves on a port (http://localhost:8787/)
  Deno.serve({ port: Number(flag("port") ?? 8787) }, serve);
}

export { desktopUrl };
