// The library models the theme test's sample worlds use (theme-test.html has no server to fetch them from): copied into
// the build under theme-test-library/<id>/ (visual.glb, thumb.png, the collision hulls), with an index.json of them.
import { readFileSync } from "node:fs";
import type { Plugin } from "vite";
import { office555 } from "../world/examples_office.ts";
import { testCourse } from "../world/examples.ts";
import type { MeshAsset } from "../world/types.ts";

export const THEME_TEST_LIBRARY = "theme-test-library";

export function themeTestLibrary(): Plugin {
  return {
    name: "theme-test-library",
    apply: "build",
    generateBundle() {
      const used = new Set(
        [...office555().items, ...testCourse().items].flatMap((item) =>
          item.kind === "mesh" ? [item.params.asset] : []
        ),
      );
      const dir = new URL("../../assets/library/", import.meta.url);
      const index: MeshAsset[] = JSON.parse(readFileSync(new URL("index.json", dir), "utf8"));
      const assets = index.filter((asset) => used.has(asset.id)).map((asset) => ({
        ...asset,
        base: `${THEME_TEST_LIBRARY}/${asset.id}`,
      }));
      for (const asset of assets) {
        for (const file of ["visual.glb", "thumb.png", ...asset.hulls]) {
          this.emitFile({
            type: "asset",
            fileName: `${asset.base}/${file}`,
            source: readFileSync(new URL(`${asset.id}/${file}`, dir)),
          });
        }
      }
      this.emitFile({
        type: "asset",
        fileName: `${THEME_TEST_LIBRARY}/index.json`,
        source: JSON.stringify(assets),
      });
    },
  };
}
