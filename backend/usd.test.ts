// Saving and reopening worlds through the USD worker: every example comes back as the same items.
//   deno task test-usd   (runs cooker/usd_worker.py through uv)

import { assert, assertAlmostEquals, assertEquals } from "jsr:@std/assert@1";
import { WorldStore } from "./usd.ts";
import { testCourse } from "../src/world/examples.ts";
import { clutterYard } from "../src/world/examples_clutter.ts";
import { playground } from "../src/world/examples_playground.ts";
import { office555 } from "../src/world/examples_office.ts";
import { keyedProject } from "../src/world/keys.ts";
import { withSpawnItems } from "../src/world/spawns.ts";
import type { Item, MeshAsset, Project } from "../src/world/types.ts";

const root = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const library = (JSON.parse(
  await Deno.readTextFile(`${root}/assets/library/index.json`),
) as MeshAsset[]).map((asset) => ({ ...asset, base: `files/library/${asset.id}` }));
const dirs = Object.fromEntries(library.map((a) => [a.id, `${root}/assets/library/${a.id}`]));

function store(dataDir: string) {
  return new WorldStore(
    { root, cookerDir: `${root}/cooker`, dataDir, projectsDir: `${dataDir}/projects`, uv: "uv" },
    { assets: () => Promise.resolve({ list: library, dirs }) },
  );
}

/** an item without its pose (compared on its own, to float precision) */
const withoutPose = ({ position: _p, rotation: _r, ...rest }: Item) => rest;

function assertSameItems(saved: Project, back: Project) {
  const expected = withSpawnItems(keyedProject(saved)).items;
  const found = new Map(back.items.map((item) => [item.id, item]));
  assertEquals(back.items.length, expected.length);
  for (const item of expected) {
    const other = found.get(item.id);
    assert(other, `item ${item.id} (${item.kind} ${item.name}) came back`);
    assertEquals(withoutPose(other), withoutPose(item));
    item.position.forEach((v, i) => assertAlmostEquals(other.position[i], v, 1e-5));
    // a rotation and its negation are the same turn
    const sign = Math.sign(item.rotation.reduce((sum, v, i) => sum + v * other.rotation[i], 0)) || 1;
    item.rotation.forEach((v, i) => assertAlmostEquals(other.rotation[i] * sign, v, 1e-5));
  }
}

Deno.test("every example world saves as USD and reopens with the same items, floors and views", async () => {
  const dataDir = await Deno.makeTempDir({ prefix: "dwb-usd-test-" });
  const worlds = store(dataDir);
  try {
    for (const project of [testCourse(), clutterYard(), playground(library, 7), office555()]) {
      project.views = [{ key: "overview", name: "Overview", eye: [10, -10, 8], target: [0, 0, 0], fov: 50 }];
      const file = await worlds.save(project);
      const { project: back, ours } = await worlds.read(file, project.name);
      assert(ours, "World Builder knows its own file");
      assertSameItems(project, back);
      assertEquals(back.floors, project.floors);
      assertEquals(back.views, project.views);
      assertEquals(back.usdImports ?? [], []);
    }
  } finally {
    await Deno.remove(dataDir, { recursive: true });
  }
});

Deno.test("both export forms reopen as the same world", async () => {
  const dataDir = await Deno.makeTempDir({ prefix: "dwb-usd-test-" });
  const worlds = store(dataDir);
  try {
    const project = testCourse();
    for (const form of ["dir", "usdz"] as const) {
      const out = form === "usdz" ? `${dataDir}/out.usdz` : `${dataDir}/out`;
      const result = await worlds.export(project, out, form);
      assertEquals(result.unresolved, []);
      const { project: back } = await worlds.read(result.path, project.name);
      assertSameItems(project, back);
    }
  } finally {
    await Deno.remove(dataDir, { recursive: true });
  }
});
