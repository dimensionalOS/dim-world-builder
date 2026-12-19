// Writes the example worlds into examples/ as USD folders (<name>/scene.usda + their files):
//   deno run -A tools/export_example.ts [parent dir]
import { WorldStore } from "../backend/usd.ts";
import { testCourse } from "../src/world/examples.ts";
import { clutterYard } from "../src/world/examples_clutter.ts";
import { packageName } from "../src/world/keys.ts";
import type { MeshAsset } from "../src/world/types.ts";

const root = new URL("..", import.meta.url).pathname.replace(/\/$/, "");
const parent = Deno.args[0] ?? `${root}/examples`;
const library = (JSON.parse(
  await Deno.readTextFile(`${root}/assets/library/index.json`),
) as MeshAsset[]).map((asset) => ({ ...asset, base: `files/library/${asset.id}` }));
const dirs = Object.fromEntries(library.map((a) => [a.id, `${root}/assets/library/${a.id}`]));
const dataDir = await Deno.makeTempDir({ prefix: "dwb-examples-" });
const store = new WorldStore(
  { root, cookerDir: `${root}/cooker`, dataDir, projectsDir: `${dataDir}/projects`, uv: "uv" },
  { assets: () => Promise.resolve({ list: library, dirs }) },
);
for (const project of [testCourse(), clutterYard()]) {
  const out = `${parent}/${packageName(project.name)}`;
  const result = await store.export(project, out, "dir", "scene.usda", true);
  console.log(
    `${result.path}: ${result.files.length} files, ${result.unresolved.length} unresolved`,
  );
}
await Deno.remove(dataDir, { recursive: true });
Deno.exit(0);
