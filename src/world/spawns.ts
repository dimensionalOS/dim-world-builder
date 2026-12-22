// Spawn points: items of kind "spawn" (older worlds kept them in Project.spawns; loading converts them).

import type { Item, Project, Quat, SpawnVolume } from "./types.ts";

/** a spawn point's volume when none is given: a robot up to 1 m wide and 2 m tall, standing on the spot */
export const DEFAULT_SPAWN_VOLUME: SpawnVolume = { size: [1, 1, 2], offset: [0, 0, 1] };

export type SpawnItem = Extract<Item, { kind: "spawn" }>;

const yawQuat = (yaw: number): Quat => [0, 0, Math.sin(yaw / 2), Math.cos(yaw / 2)];

/** the project with its old Project.spawns as spawn items (unchanged when it has none) */
export function withSpawnItems(project: Project): Project {
  if (!project.spawns?.length) return project.spawns ? project : { ...project, spawns: [] };
  const taken = new Set(project.items.map((i) => i.id));
  const items: Item[] = project.spawns.map((spawn) => {
    let id = `spawn_${spawn.name.toLowerCase().replace(/[^a-z0-9]+/g, "_")}`;
    while (taken.has(id)) id += "_";
    taken.add(id);
    return {
      id,
      kind: "spawn",
      name: spawn.name,
      floor: spawn.floor,
      position: spawn.position,
      rotation: yawQuat(spawn.yaw),
      scale: [1, 1, 1],
      params: { volume: spawn.volume ?? DEFAULT_SPAWN_VOLUME },
    };
  });
  return { ...project, items: [...project.items, ...items], spawns: [] };
}

export const spawnItems = (project: Project): SpawnItem[] =>
  project.items.filter((i): i is SpawnItem => i.kind === "spawn");

/** each spawn point's prim name: its name made a valid, unique USD name ("main", "dock_2") */
export function spawnNames(items: SpawnItem[]): Map<string, string> {
  const used = new Set<string>();
  const names = new Map<string, string>();
  for (const item of items) {
    let base = item.name.trim().replace(/[^A-Za-z0-9_]+/g, "_").replace(/^_+|_+$/g, "") || "spawn";
    if (/^[0-9]/.test(base)) base = `spawn_${base}`;
    let name = base;
    for (let n = 2; used.has(name); n++) name = `${base}_${n}`;
    used.add(name);
    names.set(item.id, name);
  }
  return names;
}
