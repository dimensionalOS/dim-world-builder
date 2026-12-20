// A USD file, as cooker/usd_world.py's inspect() reports it -> the editor's project, and an import's prims -> items.

import { emptyProject, randomHex } from "./defaults.ts";
import { DEFAULT_SPAWN_VOLUME } from "./spawns.ts";
import type { CameraView, Item, Project, Quat, SpawnVolume, UsdImport, Vec3 } from "./types.ts";

export interface InspectedItem {
  item: Item;
  position: Vec3;
  rotation: Quat;
  scale?: Vec3;
  prim: string;
  /** an imported prim's origin where its file has it now (the item's pose is on it) */
  origin?: { position: Vec3; rotation: Quat };
}

export interface Inspected {
  root: string;
  /** the layer's project data, when World Builder wrote the file */
  project: Partial<Project> | null;
  items: InspectedItem[];
  spawns: {
    name: string;
    position: Vec3;
    yaw: number;
    rotation: Quat;
    volume: SpawnVolume | null;
    /** the spawn item, when World Builder wrote it */
    data: Partial<Item> | null;
  }[];
  views: CameraView[];
  imports: (UsdImport & { items: InspectedItem[]; stamp?: string | null })[];
  /** prims (under the default prim) that are none of the above: what to import as items */
  others: string[];
  /** prims World Builder took as its own (items, spawn points, imports...) */
  taken: string[];
}

/** what prepare_import writes as meta.json */
export interface ImportMeta {
  file: string;
  name: string;
  source: string;
  correction: number[];
  hidden: string[];
  prims: {
    prim: string;
    name: string;
    node: string;
    origin: { position: Vec3; rotation: Quat };
    size: Vec3;
    center: Vec3;
  }[];
  /** the files it brings in as they were when this was made (source_stamp) */
  stamp?: string;
}

const lowest = (project: Pick<Project, "floors">) =>
  [...project.floors].sort((a, b) => a.elevation - b.elevation)[0];

/** the editor's project from a USD file: World Builder's own data where it wrote some, imports kept as they are */
export function projectFromInspected(
  inspected: Inspected,
  name: string,
  newId: () => string = () => randomHex(12),
): Project {
  const base: Project = inspected.project
    ? { ...emptyProject(name), ...inspected.project, items: [], spawns: [], views: [] } as Project
    // someone else's scene brings its own floors: no ground slab under it
    : {
      ...emptyProject(name),
      floors: [{ id: "ground", name: "Ground floor", elevation: 0 }],
      spawns: [],
    };
  const elevation = new Map(base.floors.map((f) => [f.id, f.elevation]));
  const ground = lowest(base)?.id ?? base.activeFloor;
  const onFloor = (floor: string | undefined, p: Vec3): [string, Vec3] => {
    const id = floor && elevation.has(floor) ? floor : ground;
    return [id, [p[0], p[1], p[2] - (elevation.get(id) ?? 0)]];
  };
  const placed = ({ item, position, rotation, scale }: InspectedItem): Item => {
    const [floor, local] = onFloor(item.floor, position);
    return { ...item, floor, position: local, rotation, ...(scale ? { scale } : {}) } as Item;
  };
  const spawns = inspected.spawns.map((spawn): Item => {
    const data = spawn.data?.kind === "spawn" ? spawn.data : null;
    const [floor, position] = onFloor(data?.floor, spawn.position);
    return {
      id: data?.id ?? newId(),
      ...(data?.key ? { key: data.key } : {}),
      kind: "spawn",
      name: data?.name ?? spawn.name,
      floor,
      position,
      rotation: spawn.rotation,
      scale: [1, 1, 1],
      params: { volume: spawn.volume ?? DEFAULT_SPAWN_VOLUME },
      ...(data?.notes ? { notes: data.notes } : {}),
    };
  });
  const items = [
    ...inspected.items.map(placed),
    ...inspected.imports.flatMap((imported) => imported.items.map(placed)),
    ...spawns,
  ];
  const usdImports = inspected.imports.map(({ items: _items, ...imported }) => imported);
  return {
    ...base,
    name,
    items,
    spawns: [],
    ...(inspected.views.length ? { views: inspected.views } : { views: undefined }),
    ...(usdImports.length ? { usdImports } : { usdImports: undefined }),
  };
}

/** how far to raise an import so its lowest point sits on the floor (not the floor through its middle) */
export function liftToFloor(meta: ImportMeta): number {
  let low = Infinity;
  for (const p of meta.prims) {
    const [x, y, z, w] = p.origin.rotation;
    // the world z of each corner of the prim's box (in its own frame): origin + its rotation applied to the corner
    for (const sx of [-1, 1]) {
      for (const sy of [-1, 1]) {
        for (const sz of [-1, 1]) {
          const c = [
            p.center[0] + sx * p.size[0] / 2,
            p.center[1] + sy * p.size[1] / 2,
            p.center[2] + sz * p.size[2] / 2,
          ];
          const rz = 2 * (x * z - w * y) * c[0] + 2 * (y * z + w * x) * c[1] +
            (1 - 2 * (x * x + y * y)) * c[2];
          low = Math.min(low, p.origin.position[2] + rz);
        }
      }
    }
  }
  return Number.isFinite(low) ? -low : 0;
}

/** an import's record and one item per prim it offers, on a floor; `lift` (default: liftToFloor) raises them all */
export function importItems(
  id: string,
  meta: ImportMeta,
  floor: string,
  elevation: number,
  newId: () => string,
  lift: number = liftToFloor(meta),
): { record: UsdImport; items: Item[] } {
  const record: UsdImport = {
    id,
    name: meta.name,
    file: meta.file,
    correction: meta.correction,
    hidden: meta.hidden,
    prims: meta.prims.map((p) => p.prim),
  };
  const items = meta.prims.map((p): Item => ({
    id: newId(),
    name: p.name,
    kind: "usd",
    floor,
    position: [p.origin.position[0], p.origin.position[1], p.origin.position[2] - elevation + lift],
    rotation: p.origin.rotation,
    scale: [1, 1, 1],
    params: {
      import: id,
      prim: p.prim,
      node: p.node,
      origin: p.origin,
      size: p.size,
      center: p.center,
    },
  }));
  return { record, items };
}
