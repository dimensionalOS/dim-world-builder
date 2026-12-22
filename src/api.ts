// The app's own server (backend/main.ts), through relative URLs (Desktop serves the page at /apps/<name>/).
import type { Item, MeshAsset, Project, Vec3 } from "./world/types.ts";
import { packageName } from "./world/keys.ts";
import type { Clip } from "./world/clips.ts";
import type { ImportMeta } from "./world/usd_read.ts";

export async function json<T = unknown>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.error ?? `${response.status} ${response.statusText}`);
  }
  return body as T;
}

const send = <T>(method: string, url: string, body: unknown) =>
  json<T>(url, {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });

export const library = () => json<MeshAsset[]>("api/library");

export const listProjects = () => json<{ projects: string[] }>("api/projects");
// the saved version each world was last loaded or saved at here: a save names it, so the backend can merge in changes made since
const baseVersions = new Map<string, string>();

export async function loadProject(name: string): Promise<Project> {
  const response = await fetch(`api/internal/projects/${encodeURIComponent(name)}`);
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(body?.error ?? `${response.status} ${response.statusText}`);
  baseVersions.set(packageName(name), response.headers.get("x-world-version") ?? "");
  return body as Project;
}

export interface SaveResult {
  saved: string;
  alsoSaved?: string;
  version: string;
  /** the world changed since this page's version: the backend merged this page's edits into it; this is the result */
  merged?: Project;
}
/** saves the page's world; throws a SaveConflict when it changed elsewhere and can't be merged */
export async function saveProject(project: Project): Promise<SaveResult> {
  const name = packageName(project.name);
  const base = baseVersions.get(name);
  const query = base === undefined ? "" : `?base=${encodeURIComponent(base)}`;
  const response = await fetch(
    `api/internal/projects/${encodeURIComponent(project.name)}${query}`,
    {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(project),
    },
  );
  const body = await response.json().catch(() => null);
  if (response.status === 409) throw new SaveConflict(body?.error ?? "changed elsewhere");
  if (!response.ok) throw new Error(body?.error ?? `${response.status} ${response.statusText}`);
  baseVersions.set(name, body.version);
  return body as SaveResult;
}
export class SaveConflict extends Error {}

/** write the world anywhere as a .usda (its files beside it) or a .usdz (a folder: <name>.usda in it); later saves go there too */
export const saveAs = (project: Project, path: string) =>
  send<{ saved: string }>("POST", "api/internal/save-as", { project, path });
/** saved worlds that also save to a file elsewhere: { name: path } */
export const linkedFiles = () => json<Record<string, string>>("api/internal/linked");

export interface ExportResult {
  /** the scene file written: <folder>/scene.usda, or the .usdz */
  path: string;
  name: string;
  format: "dir" | "usdz";
  /** what was written (a folder: paths inside it) */
  files: string[];
  /** asset paths the scene names that don't resolve (should be none) */
  unresolved: string[];
}
export const exportWorld = (project: Project, parentDir: string, format: "dir" | "usdz") =>
  send<ExportResult>("POST", "api/export", { project, parentDir, format });

/** what importing a USD file made: a copy in the app's data and its prims (backend: cooker/usd_world.py prepare_import) */
export interface UsdImportJob {
  id: string;
  /** what this status shows, to pass back as `after` */
  seen?: string;
  state: "running" | "done" | "failed";
  stage: string;
  result?: { import: ImportMeta & { id: string } };
}
/** import a USD file by its path on this machine (its references come along) */
export const startUsdImportPath = (path: string) =>
  send<{ job: string }>("POST", "api/internal/import-usd", { path });
/** import an uploaded USD file (self-contained: a .usdz, or a .usda/.usdc that references nothing) */
export function startUsdImportUpload(file: File) {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "usdz";
  const name = file.name.replace(/\.[^.]+$/, "");
  return json<{ job: string }>(
    `api/internal/import-usd?ext=${encodeURIComponent(ext)}&name=${encodeURIComponent(name)}`,
    { method: "POST", body: file },
  );
}
/** a USD import's state; with `after` (a status's `seen`), the server answers when it next changes */
export const usdImportStatus = (job: string, after?: string) =>
  json<UsdImportJob>(
    `api/internal/import-usd/${encodeURIComponent(job)}${
      after ? `?after=${encodeURIComponent(after)}` : ""
    }`,
  );

export interface DirListing {
  path: string;
  parent: string;
  home: string;
  dirs: string[];
  /** USD files (and old .json worlds) */
  files: string[];
  /** the dirs that are USD worlds (they have a scene.usda) */
  worlds: string[];
  error?: string;
}
/** a saved world by name, a file or export folder by path, or a project as JSON; show: false = no Desktop */
export const openWorld = (
  body: { name?: string; path?: string; project?: unknown; show?: boolean },
) => send<{ opened: string; items: number; savesTo?: string }>("POST", "api/open", body);

export const listDirs = (path: string) =>
  json<DirListing>(`api/internal/dirs?path=${encodeURIComponent(path)}`);

export interface CookJob {
  id: string;
  /** what this status shows, to pass back as `after` */
  seen?: string;
  name: string;
  state: "running" | "done" | "failed";
  stage: string;
  progress: number;
  log: string[];
  asset?: MeshAsset;
}
export function startImport(file: File, name: string, height: number | null) {
  const ext = file.name.split(".").pop()?.toLowerCase() ?? "glb";
  const query = new URLSearchParams({ name, ext, ...(height ? { height: String(height) } : {}) });
  return json<{ job: string }>(`api/internal/import?${query}`, { method: "POST", body: file });
}
/** a cook's state; with `after` (a status's `seen`), the server answers when it next changes */
export const importStatus = (job: string, after?: string) =>
  json<CookJob>(`api/internal/import/${job}${after ? `?after=${encodeURIComponent(after)}` : ""}`);

/** one item clipping into another (backend: cooker/check_clips.py, MuJoCo contacts), classified (world/clips.ts) */
export type { Clip } from "./world/clips.ts";
export const checkClips = (project: Project) =>
  send<{ clips: Clip[]; problems: number; expected: number; warnings: string[] }>(
    "POST",
    "api/check",
    { project },
  );

/** this page's world and selection, for agents (GET api/selection answers with the latest page's) */
export const reportSelection = (world: string, ids: string[], items: Item[]) =>
  send<{ selected: number }>("POST", "api/internal/selection", { world, ids, items });

/** this page's view, for agents (GET api/camera answers with the latest page's) */
export const reportCamera = (world: string, eye: Vec3, target: Vec3, fov: number) =>
  send<{ ok: boolean }>("POST", "api/internal/camera", { world, eye, target, fov });
