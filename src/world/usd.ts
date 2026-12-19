// Project -> the description cooker/usd_world.py writes as a USD scene (the save format and the export).

import { buildWorld, type Shape } from "./geometry.ts";
import { keyedProject, packageName } from "./keys.ts";
import { withAnnotations } from "./annotations.ts";
import { spawnItems, spawnNames, withSpawnItems } from "./spawns.ts";
import type { Item, MeshAsset, Project, Quat, SpawnVolume, Vec3 } from "./types.ts";

export interface UsdShape extends Shape {
  /** an image on the shape (an AprilTag): its file on this machine */
  textureFile?: string;
}

export interface UsdBody {
  name: string;
  pos: Vec3;
  quat: Quat;
  /** the item it is (World Builder reads it back from the prim's customData) */
  item?: Item;
  /** made from other data (a floor's slab): skipped when read back */
  generated?: string;
  mover?: { waypoints: Vec3[]; speed: number; mode: string; heading: string };
  shapes: UsdShape[];
  lights?: unknown[];
}

export interface UsdDescription {
  root: string;
  /** the project's own data, kept in the layer's customLayerData (items, spawns and views live on their prims) */
  project: Omit<Project, "items" | "spawns" | "views">;
  bodies: UsdBody[];
  spawns: { name: string; pos: Vec3; quat: Quat; volume: SpawnVolume; data: Item }[];
  views: Project["views"];
  /** mesh assets used, with the folder holding their files */
  assets: Record<string, Pick<MeshAsset, "id" | "visuals" | "hulls" | "usd"> & { dir: string }>;
  imports: {
    id: string;
    name: string;
    file: string;
    correction: number[];
    hidden: string[];
    prims: string[];
    items: { prim: string; item: Item; pos: Vec3; quat: Quat; scale: Vec3 }[];
  }[];
}

export interface UsdMachine {
  /** asset id -> the folder holding its files */
  assetDirs: Record<string, string>;
  /** a texture path as shapes name it (under the app's assets/) -> its file */
  texture: (path: string) => string;
}

export function usdDescription(
  unkeyed: Project,
  assets: Record<string, MeshAsset>,
  machine: UsdMachine,
): UsdDescription {
  const project = keyedProject(withSpawnItems(withAnnotations(unkeyed)));
  const built = buildWorld(project, assets);
  const items = new Map(project.items.map((item) => [item.id, item]));
  const movers = new Map(built.movers.map((m) => [m.body, m]));
  const elevation = new Map(project.floors.map((f) => [f.id, f.elevation]));
  const usedAssets: UsdDescription["assets"] = {};
  const bodies: UsdBody[] = [];
  for (const body of built.bodies) {
    const item = items.get(body.itemId);
    if (item?.kind === "usd" || item?.kind === "spawn") continue;
    const shapes: UsdShape[] = [];
    const looks = new Set<string>();
    for (const shape of body.shapes) {
      if (shape.meshFile) {
        const asset = assets[shape.meshFile.asset];
        const dir = machine.assetDirs[shape.meshFile.asset];
        if (!asset || !dir) continue;
        usedAssets[asset.id] = {
          id: asset.id,
          visuals: asset.visuals,
          hulls: asset.hulls,
          dir,
          ...(asset.usd ? { usd: asset.usd } : {}),
        };
        // an asset's look is one prim in the USD (its visual files, at each detail level: the "lod" variant set)
        if (shape.role === "visual") {
          if (looks.has(asset.id)) continue;
          looks.add(asset.id);
        }
      }
      shapes.push(
        shape.texture ? { ...shape, textureFile: machine.texture(shape.texture) } : shape,
      );
    }
    const mover = movers.get(body.name);
    bodies.push({
      name: body.name,
      pos: body.pos,
      quat: body.quat,
      ...(item ? { item } : { generated: body.kind }),
      ...(mover
        ? {
          mover: {
            waypoints: mover.waypoints,
            speed: mover.speed,
            mode: mover.mode,
            heading: mover.heading,
          },
        }
        : {}),
      shapes,
      ...(body.lights ? { lights: body.lights } : {}),
    });
  }
  const imports = (project.usdImports ?? []).map((imported) => ({
    id: imported.id,
    name: imported.name,
    file: imported.file,
    correction: imported.correction,
    hidden: imported.hidden,
    prims: imported.prims,
    items: project.items.flatMap((item) =>
      item.kind === "usd" && item.params.import === imported.id
        ? [{
          prim: item.params.prim,
          item,
          pos: [
            item.position[0],
            item.position[1],
            item.position[2] + (elevation.get(item.floor) ?? 0),
          ] as Vec3,
          quat: item.rotation,
          scale: item.scale,
        }]
        : []
    ),
  }));
  const spawnList = spawnItems(project);
  const names = spawnNames(spawnList);
  const spawns = spawnList.map((spawn) => ({
    name: names.get(spawn.id)!,
    pos: [
      spawn.position[0],
      spawn.position[1],
      spawn.position[2] + (elevation.get(spawn.floor) ?? 0),
    ] as Vec3,
    quat: spawn.rotation,
    volume: spawn.params.volume,
    data: spawn,
  }));
  const { items: _items, spawns: _spawns, views, ...rest } = project;
  return {
    root: packageName(project.name),
    project: rest,
    bodies,
    spawns,
    views,
    assets: usedAssets,
    imports,
  };
}
