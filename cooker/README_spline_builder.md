# Spline builder

Roads and sidewalks (and later rivers) as networks of swept cross-sections, the way road-builder games lay
streets: a path is stretched from an anchor along a spline and its cross-section is swept along it; a junction
(or a sidewalk's plaza) is its own piece, made from the cross-sections of the arms that reach it; path ends
snap onto its mouths, and two path ends join, by moving only their ends onto a shared row (blended back over 20x
the move), so no seam opens and the pieces' bodies stay where the data put them. Everything is one welded mesh
per detail level; a check finds every crack or T-junction.

Code: `cooker/spline_builder/`
- `spline_kit.py`: the core. It knows nothing about roads: paths (line, arc, Catmull-Rom spline), sweep
  (`extrude` / `emit`), `join` / `snap` / `snap_edge` (the seam-closing joins), `junction` (a node from its
  arms), `end_cap`, `extrude_along` (a strip along another network's edge), the welded `Pool` with its
  `open_inside` check and step log.
- `road_kit.py`: the road kind: lanes and their paint (MUTCD widths and dashes), and per side, each optional,
  parking, a bike lane, a shoulder, and a curb, either a `gutter` curb (a gutter pan and a face) or a `lip` curb
  (a mountable rounded bump). A road ends at its curb's back; sidewalks are their own network.
- `sidewalk_kit.py`: the sidewalk kind: a walkway with its own width profile, edges open, curbed, or joined to a
  road's curb back (`along_network`), plazas as its nodes.
- `network.py`: builds a network from its JSON spec (below). `usda.py` writes it alone as USD text;
  `usd_author.py` authors it into a world's stage. `cli.py` is what the backend runs.

Tests: `uv run --project cooker python cooker/test_spline_builder.py`

## The network spec (a project's `splines`)

The editor keeps the network in the World Builder project as `project.splines` (saved and loaded with the
project, like `annotations`). Lengths in metres, the plan in x / y, z up.

```json
{
  "version": 1,
  "levels": ["low", "medium", "high"],
  "paths": [
    {
      "id": "main", "kind": "road",
      "points": [[-40, 0], [-11, 0]],
      "z": 0.0,
      "profile": {
        "lanes": [[3.3], [3.3]],
        "two_way": true,
        "sides": [
          {"parking": 2.2, "bike": 0, "shoulder": 0, "curb": {"kind": "gutter", "height": 0.15}},
          {"parking": 2.2, "curb": {"kind": "lip", "height": 0.08}}
        ]
      },
      "widths": [{"at": 0, "side": 0, "band": "parking", "value": 2.2}, {"at": 20, "side": 0, "band": "parking", "value": 0.5}]
    },
    {
      "id": "walk", "kind": "sidewalk",
      "points": [[-40, 20], [-20, 25], [-5, 22]],
      "profile": {"width": [1.2, 1.2], "edges": [{"kind": "open"}, {"kind": "curb", "height": 0.15}]},
      "widths": [{"at": 0, "side": 1, "value": 1.2}, {"at": 15, "side": 1, "value": 2.0}]
    }
  ],
  "nodes": [{"id": "j1", "at": [0, 0], "radius": 4.57, "arms": [{"path": "main", "end": "end"}, {"path": "side", "end": "start"}]}],
  "joins": [{"a": "main", "a_end": "end", "b": "next", "b_end": "start"}],
  "attach": [{"road": "main", "side": "right", "width": 3.0, "id": "main_walk_r"}]
}
```

- `paths[].points`: control points, a Catmull-Rom spline through them (two points: a straight). The editor's
  "drag to stretch" moves the last point; "move a control point" changes one.
- `paths[].z`: one height, or one per control point.
- `paths[].profile`: a road's lanes per half (right, then left of the path's direction) and its two sides; a
  sidewalk's half widths and its two edges (`open`, `curb`).
- `paths[].widths`: width profiles along the path, linear between keys (`at`: metres along the path; `side`: 0
  right, 1 left; `band`: a road's `lane`, `parking`, `bike` or `shoulder`; a sidewalk's half width). The
  junction mouths take each arm's width at its end.
- `nodes[]`: a junction (road) or plaza (sidewalk) at `at`; its arms name a path end each; `radius`: the curb
  radius of its corners. An arm's path end runs to the node's mouth (snapped on).
- `joins[]`: two path ends joined end to end (the seam-closing blend).
- `attach[]`: a sidewalk along one side of a road, its street edge welded to the curb's back.

## The API (backend, `backend/main.ts`)

All bodies and answers are JSON.

`POST /api/splines/build` body `{ "splines": <spec>, "levels"?: ["low", "medium", "high"], "log"?: true }`
answers:

```json
{
  "levels": {
    "medium": {
      "meshes": [
        {"look": "asphalt", "positions": [x, y, z, ...], "uvs": [u, v, ...], "ids": [weld id per corner, ...],
         "triangles": 812, "overlay": false}
      ],
      "triangles": 5989, "vertices": 3120,
      "open_edges": [[[x, y, z], [x, y, z]]]
    }
  },
  "materials": {"medium": {"asphalt": {"tint": [r, g, b], "color": "/files/spline-materials/asphalt_color.jpg", "tile_m": 16}}},
  "log": [{"step": 0, "kind": "junction", "piece": "j1", ...}, {"kind": "mouth", ...}, {"kind": "extrude", "row": 3, "s": 3.0, "ids": [...], "xyz": [[x, y, z], ...]}, ...]
}
```

- `meshes`: one per look, unindexed triangles (three corners each), ready for a `THREE.BufferGeometry`
  (`position`, `uv`). `uvs` are metres: divide by the material's `tile_m`. `overlay` looks (`paint_*`) lie a few
  millimetres over the ground; draw them after it (`polygonOffset`). `ids` are the welded vertex ids: a vertex
  two pieces share has one id (highlight the welds).
- `open_edges`: cracks or T-junctions, as edges; empty is right.
- `materials`: per level and look; `color` / `normal` / `roughness` are served by the backend; low is flat
  colours (`tint`, linear RGB).
- `log`: the build's steps in order (`junction`, `mouth`, `corner`, `patch`, `extrude` rows, `join`, `paint`,
  `along`): replay it to animate the build.

`POST /api/splines/check` body `{ "splines": <spec> }` answers `{ "<level>": {"open_edges": n, "triangles": n} }`.

`POST /api/splines/usd` body `{ "splines": <spec>, "path": "/abs/out.usda" }` writes USD (a `lod` variant set,
one mesh per look, materials bound) and answers `{ "out": path, "levels": {level: triangles} }`.

`GET /files/spline-materials/<file>`: a material's texture.

## Materials (`assets/spline_materials`)

Made from CC0 ambientCG scans by `spline_builder/materials.py` (run from `cooker/`:
`uv run python -m spline_builder.materials ../assets/spline_materials`); `materials.json` lists each level's looks,
`SOURCES.json` each scan's source, licence and recipe. Low is flat colours, medium a colour texture alone, high the
full PBR set. The textures are high-passed and re-tiled so no blotch or period repeats across a street; asphalt and
the gutter use world UVs. `DIM_WORLD_BUILDER_SPLINE_MATERIALS` points the backend at another folder.

Saving and loading: `project.splines` is part of the project, so it is saved with the world and read back with it.
Every save and export writes the network into the world's USD too (cooker/usd_world.py, `spline_builder/usd_author.py`):
`/<world>/splines/visual` (a "lod" variant set: high, medium, low; one mesh per look) and
`/<world>/splines/collision` (one convex prism per low-level ground triangle, MuJoCo's collision group), marked
generated so reading the world back skips it.
