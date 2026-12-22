# World Builder

Build 3D worlds as USD scenes for dimos's sim (sim2), open anyone's USD scene, drop a robot in.

## How to install

```sh
# 1. dimOS Desktop (Mac or Linux)
curl -fsSL https://raw.githubusercontent.com/dimensionalOS/dimos-desktop-releases/main/install.sh | bash
# 2. World Builder, as a Desktop app
dimos-desktop install github.com/dimensionalOS/dim-world-builder --ref main
```

![tour](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/0_playground_tour.gif)

## USD in, USD out

- **Saved worlds are USD.** Each saved world is a `scene.usda` in the app's data. World Builder's
  own items (rooms, stairs, hills, shapes, meshes...) are prims that keep their settings in
  `customData`, so they stay editable; floors, labels and groups are in the layer's
  `customLayerData`. Older `.json` worlds are converted once.
- **Open any USD file** (Open → File: `.usda`, `.usdc`, `.usdz`, `.usd`, or a folder holding
  `scene.usda`). A world World Builder wrote comes back as it was, and keeps saving to that file.
  Anyone else's scene (sim2's `office_555`, a Sketchfab `.usdz`) opens as a copy: each top prim
  under its default prim (looking inside Scopes) is an item you can move, turn, scale or delete; its
  materials, physics and children stay the file's. A Y-up or centimeter scene is turned to Z-up
  meters. Import (the Items tab) brings a USD file into the open world.
- **Export** (top right): a folder `<name>/scene.usda` with every layer, mesh and texture it uses
  beside it (relative paths), or one `<name>.usdz`. Save → "Save as file…" writes a `.usda` or
  `.usdz` anywhere and keeps it up to date.
- **Spawn points** are items (Builders → Spawn point): a pose, the robot's forward as an arrow, and
  the volume it accepts as a see-through box (size and center in the inspector). They export as
  `DimosSpawnAPI` prims under `<name>/spawns/<spawn>`, each with a guide-purpose Cube for its
  volume, the way sim2 reads them; a scene's own spawn points open as spawn items.

What the export holds, for sim2: collision on shapes that collide (`PhysicsCollisionAPI`; meshes
collide as convex hulls, so a hill is one convex prism per triangle, sampled at half the finest
wavelength of its noise); collision-only shapes are guides in MuJoCo geom group 1 (sim2's collision
group: its lidars and cameras skip them); a moving item is a kinematic rigid body welded in place,
its path in `customData`; remembered views are Camera prims; mesh data lives in layers of its own
and every prim naming a file declares its sha256 in `assetInfo["version"]`, which sim2 requires.

**Rust render** (the toolbar switch): the saved world's USD drawn by
[usdcam](https://crates.io/crates/usdcam) from the editor's camera, over the editor's own view, so
you see the scene as sim2's camera does (its materials, lights, sky and look settings), with no
blueprint running. Its frames reach the page as video: the server publishes each one on zenoh (a
`sensor_msgs.Image` on `dimos/world_builder/render/<page>/`) and Desktop's zenoh-gateway streams it as
hardware-encoded H.264 over WebRTC. The Desktop install ships usdcam and zenoh-deno; elsewhere it's
`usdcam` on the PATH (or `--usdcam <path>`) and `--zenoh-deno <its mod.ts>`.

## Use an export in dimos (sim2)

```python
from pathlib import Path
from dimos.packages.sim2.protocols.scene import Environment

MY_WORLD = Environment(Path("~/dimos_worlds/my_world/scene.usda").expanduser(), "my_world/spawns/main")
# then a sim2 blueprint on it, as dimos's own environments are used: MujocoSim.blueprint(env=MY_WORLD)
```

Check a robot stands in it (from a dimos checkout with sim2 and the M20 packages, in its Python 3.12
venv):

```sh
python verify/sim2_m20_stands.py ~/dimos_worlds/my_world/scene.usda --spawn main --seconds 10
```

## Editing

|                                                                                                                                                               |                                                                                                                                               |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| Import a GLB (cooked into convex hulls) ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/1_import_and_cook.gif)                | Move / rotate / scale ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/2_add_move_rotate_scale.gif)            |
| Stairs: straight, switchback, spiral, open risers, railings ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/3_stairs.gif)     | Bumpy hills ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/4_hills.gif)                                      |
| 80 assets + clutter ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/5_asset_palette.gif)                                      | Floors ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/6_floors.gif)                                          |
| Rooms, doors, windows, ceilings ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/7_rooms.gif)                                  | Moving obstacles ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/8_moving_objects.gif)                        |
| Holes + AprilTags ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/11_holes_and_apriltags.gif)                                 | Drain grates, lights, saved views ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/12_grates_lights_views.gif) |
| The 555 office, rebuilt from lidar maps; walking people ![](https://github.com/dimensionalOS/dim-world-builder/releases/download/v0.1.0/13_office_people.gif) |                                                                                                                                               |

Agents: every action is an endpoint (`dimos.yaml`); `deno run -A tools/dwb.ts --help` is the CLI
(`dwb open --path
scene.usda`, `dwb save-as --name w --path w.usdz`,
`dwb export --name w --format usdz`, `dwb import-usd --name w
--path room.usda`). `dwb check`
reports clipping (edits, generate and export return the same warnings). Example built that way:
[tools/examples/office_555.ts](tools/examples/office_555.ts).

Reference photos: `POST api/images` (a JPEG/PNG body) returns `{ id, src }`; an item of kind `image`
(`params: { src, width, height, opacity?, doubleSided? }`) shows it on a plane in the item's local
y-z, centered on its position, facing +x. It is visual only: no collision, not in the clip check,
left out of the export. `GET api/selection` is what the user has selected in the page used last.

Working on a world with an agent: changes made through the API
(`POST`/`PATCH`/`DELETE api/project/items`, `POST api/project`, `POST api/project/undo`, ...) show
up live in the open pages, keeping their view and selection; a page with unsaved edits keeps them
and asks before loading the new version. `GET|POST api/camera` reads or moves the user's view,
`POST api/highlight` blinks items, `GET api/project/history` lists a world's last 50 versions. Items
can carry `notes`.

## Roads and sidewalks (spline networks)

A world's roads and sidewalks are spline networks (`project.splines`): paths swept with a cross-section (a road's
lanes, paint, gutter or lip curbs, parking and bike lanes; a sidewalk as its own network, joined to a road's curb
back), junctions and plazas made from their arms, ends joined without seams, three detail levels. The backend
builds them (`POST api/splines/build`, `api/splines/check`, `api/splines/usd`) and every save and export writes them
into the world's USD (`/<world>/splines`: a lod variant per level, and collision). Code, spec and API:
[cooker/README_spline_builder.md](cooker/README_spline_builder.md).

## Develop

```sh
deno run -A backend/main.ts --port 8797 & API_PORT=8797 deno task dev
deno task test && deno task check && dimos-desktop app check .
uv run --project cooker pytest cooker   # the USD reader/writer (cooker/usd_world.py)
deno task update-hashes   # after changing deno.json or deno.lock: flake.nix's hashes for the page
```
