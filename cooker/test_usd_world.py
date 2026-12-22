"""usd_world on small worlds (uv run --project cooker pytest): read back, spawn points, exports, imports, clips."""

import hashlib
import json
import math
from pathlib import Path

import mujoco
import numpy as np
import mujoco._usd  # noqa: F401  (MuJoCo's USD reader)
from pxr import Gf, Sdf, Usd, UsdGeom, UsdPhysics
import pytest

import usd_world

IDENTITY = [0, 0, 0, 1]


def box_body(name, pos, size=(1, 1, 1), **extra):
    item = {"id": name, "name": name, "kind": "primitive", "floor": "ground", "position": list(pos)}
    return {
        "name": name,
        "pos": list(pos),
        "quat": IDENTITY,
        "item": item,
        "shapes": [{"type": "box", "pos": [0, 0, 0], "quat": IDENTITY, "size": [s / 2 for s in size], "rgba": [0.8, 0.2, 0.2, 1], "role": "both"}],
        **extra,
    }


def spawn(name, pos, size=(1, 1, 2)):
    return {
        "name": name,
        "pos": list(pos),
        "quat": IDENTITY,
        "volume": {"size": list(size), "offset": [0, 0, size[2] / 2]},
        "data": {"id": f"spawn_{name}", "kind": "spawn", "name": name, "floor": "ground"},
    }


def world(bodies, spawns=(), imports=()):
    return {
        "root": "test_world",
        "project": {"format": "dim-world-builder.project.v1", "name": "test_world", "floors": [{"id": "ground", "name": "Ground", "elevation": 0}], "activeFloor": "ground"},
        "bodies": list(bodies),
        "spawns": list(spawns),
        "views": [{"key": "overview", "name": "Overview", "eye": [6, -6, 5], "target": [0, 0, 0], "fov": 50}],
        "assets": {},
        "imports": list(imports),
    }


@pytest.fixture
def cache(tmp_path):
    return tmp_path / "cache"


def test_a_written_world_reads_back_its_items_spawn_points_and_views(tmp_path, cache):
    scene = tmp_path / "scene.usda"
    mover = {"waypoints": [[0, 0, 0.5], [2, 0, 0.5]], "speed": 1, "mode": "loop", "heading": "path"}
    usd_world.write_scene(
        world([box_body("crate", [0, 0, 0.5]), box_body("cart", [3, 0, 0.5], mover=mover)], [spawn("main", [-2, 0, 0]), spawn("dock", [-4, 0, 0], (0.6, 0.6, 0.8))]),
        scene,
        cache,
    )
    found = usd_world.inspect(str(scene))
    assert found["project"]["name"] == "test_world"
    assert sorted(i["item"]["id"] for i in found["items"]) == ["cart", "crate"]
    crate = next(i for i in found["items"] if i["item"]["id"] == "crate")
    assert crate["position"] == pytest.approx([0, 0, 0.5])
    spawns = {s["name"]: s for s in found["spawns"]}
    assert set(spawns) == {"main", "dock"}
    assert spawns["dock"]["volume"]["size"] == pytest.approx([0.6, 0.6, 0.8])
    assert spawns["dock"]["volume"]["offset"] == pytest.approx([0, 0, 0.4])
    assert spawns["main"]["data"]["kind"] == "spawn"
    assert [v["key"] for v in found["views"]] == ["overview"]
    assert found["others"] == []


def test_spawn_points_are_dimos_spawn_prims_with_a_guide_volume(tmp_path, cache):
    scene = tmp_path / "scene.usda"
    usd_world.write_scene(world([], [spawn("main", [1, 2, 0])]), scene, cache)
    stage = Usd.Stage.Open(str(scene))
    prim = stage.GetPrimAtPath("/test_world/spawns/main")
    assert "DimosSpawnAPI" in prim.GetMetadata("apiSchemas").GetAddedOrExplicitItems()
    volume = stage.GetPrimAtPath("/test_world/spawns/main/volume")
    assert UsdGeom.Imageable(volume).GetPurposeAttr().Get() == UsdGeom.Tokens.guide


def test_a_spawn_point_is_any_prim_with_dimos_spawn_api_whatever_its_path(tmp_path):
    # sim2's layout: a sublayer overs a typeless parent with DimosSpawnAPI Xforms, each with a guide Cube volume
    (tmp_path / "spawns.usda").write_text("""#usda 1.0
(
    defaultPrim = "w"
    upAxis = "Z"
)
over "w" {
    def "starts" {
        def Xform "robot" (prepend apiSchemas = ["DimosSpawnAPI"]) {
            double3 xformOp:translate = (1, 2, 0)
            uniform token[] xformOpOrder = ["xformOp:translate"]
            def Cube "volume" {
                uniform token purpose = "guide"
                double size = 1
                float3 xformOp:scale = (0.8, 0.8, 1.9)
                double3 xformOp:translate = (0, 0, 0.95)
                uniform token[] xformOpOrder = ["xformOp:translate", "xformOp:scale"]
            }
        }
    }
    def "spawns" {
        def Cube "not_a_spawn" {}
    }
}
""")
    (tmp_path / "scene.usda").write_text("""#usda 1.0
(
    defaultPrim = "w"
    metersPerUnit = 1
    upAxis = "Z"
    subLayers = [@spawns.usda@]
)
def Xform "w" {}
""")
    found = usd_world.inspect(str(tmp_path / "scene.usda"))
    assert [s["name"] for s in found["spawns"]] == ["robot"]
    assert found["spawns"][0]["position"] == pytest.approx([1, 2, 0])
    assert found["spawns"][0]["volume"]["size"] == pytest.approx([0.8, 0.8, 1.9])
    assert found["spawns"][0]["volume"]["offset"] == pytest.approx([0, 0, 0.95])
    assert "spawns/not_a_spawn" in found["others"]


def test_mujoco_reads_the_scene_static_items_collide_a_mover_is_a_welded_rigid_body(tmp_path, cache):
    scene = tmp_path / "scene.usda"
    mover = {"waypoints": [[0, 0, 0.5], [2, 0, 0.5]], "speed": 1, "mode": "loop", "heading": "path"}
    usd_world.write_scene(world([box_body("crate", [0, 0, 0.5]), box_body("cart", [3, 0, 0.5], mover=mover)]), scene, cache)
    model = mujoco.MjSpec.from_file(str(scene)).compile()
    cart = model.body("/test_world/Geometry/cart")
    assert model.body_jntnum[cart.id] == 0
    crate = next(g for g in range(model.ngeom) if model.geom(g).name.endswith("crate/s0"))
    assert model.geom_contype[crate] == 1
    assert UsdPhysics.RigidBodyAPI(Usd.Stage.Open(str(scene)).GetPrimAtPath("/test_world/Geometry/cart")).GetKinematicEnabledAttr().Get()


def test_an_inline_mesh_lives_in_a_layer_of_its_own(tmp_path, cache):
    scene = tmp_path / "scene.usda"
    cone = box_body("cone", [0, 0, 0])
    cone["shapes"] = [{"type": "mesh", "pos": [0, 0, 0], "quat": IDENTITY, "size": [], "mesh": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1], "faces": [0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3]}, "rgba": [1, 0.5, 0, 1], "role": "both"}]
    usd_world.write_scene(world([cone]), scene, cache)
    # the layer kept in a name: a spec lives only as long as its layer
    layer = Sdf.Layer.FindOrOpen(str(scene))
    spec = layer.GetPrimAtPath("/test_world/Geometry/cone/s0")
    assert "points" not in [a.name for a in spec.attributes]
    assert spec.referenceList.prependedItems[0].assetPath.endswith(".usdc")
    assert len(Usd.Stage.Open(str(scene)).GetPrimAtPath("/test_world/Geometry/cone/s0").GetAttribute("points").Get()) == 4


@pytest.mark.parametrize("form", ["dir", "usdz"])
def test_both_export_forms_open_with_every_path_resolved_and_the_same_items(tmp_path, cache, form):
    hill = box_body("hill", [5, 5, 0])
    hill["shapes"] = [{"type": "hfield", "pos": [0, 0, 0], "quat": IDENTITY, "size": [], "hfield": {"nrow": 5, "ncol": 5, "size": [2, 2, 0.5, 0.1], "elevation": [((i % 5) * (i // 5)) / 16 for i in range(25)]}, "rgba": [0.3, 0.6, 0.3, 1], "role": "both"}]
    desc = world([box_body("crate", [0, 0, 0.5]), hill], [spawn("main", [-2, 0, 0])])
    out = tmp_path / ("out.usdz" if form == "usdz" else "out")
    result = usd_world.export(desc, out, form, cache)
    assert result["unresolved"] == []
    found = usd_world.inspect(result["path"])
    assert sorted(i["item"]["id"] for i in found["items"]) == ["crate", "hill"]
    assert [s["name"] for s in found["spawns"]] == ["main"]
    if form == "dir":
        # every referenced layer sits inside the folder, named relatively
        assert all(not Path(f).is_absolute() for f in result["files"])
        assert len(result["files"]) >= 2


def test_export_declares_each_named_files_sha256_as_sim2_requires(tmp_path, cache):
    cone = box_body("cone", [0, 0, 0])
    cone["shapes"] = [{"type": "mesh", "pos": [0, 0, 0], "quat": IDENTITY, "size": [], "mesh": {"vertices": [0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1], "faces": [0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3]}, "rgba": [1, 0.5, 0, 1], "role": "both"}]
    result = usd_world.export(world([cone]), tmp_path / "out", "dir", cache)
    stage = Usd.Stage.Open(result["path"])
    prim = stage.GetPrimAtPath("/test_world/Geometry/cone/s0")
    referenced = prim.GetPrimStack()[-1].layer.realPath
    expected = "sha256:" + hashlib.sha256(Path(referenced).read_bytes()).hexdigest()
    assert prim.GetAssetInfoByKey("version") == expected


def test_the_clip_check_finds_boxes_pushed_into_each_other_not_ones_apart(tmp_path, cache):
    def clips(x):
        scene = tmp_path / f"scene_{x}.usda"
        usd_world.write_scene(world([box_body("a", [0, 0, 0.5]), box_body("b", [x, 0, 0.5])]), scene, cache)
        owners = {f"Geometry/{n}": {"key": n, "name": n, "kind": "box"} for n in ("a", "b")}
        return usd_world.clips(str(scene), owners)["clips"]

    found = clips(0.8)
    assert len(found) == 1 and found[0]["depth_m"] == pytest.approx(0.2, abs=0.01)
    assert clips(2.0) == []


def test_the_gap_check_finds_pieces_that_almost_meet_within_reach(tmp_path, cache):
    scene = tmp_path / "scene.usda"
    # two 1 m boxes, 3 cm apart; a third far away
    usd_world.write_scene(world([box_body("a", [0, 0, 0.5]), box_body("b", [1.03, 0, 0.5]), box_body("c", [5, 0, 0.5])]), scene, cache)
    owners = {f"Geometry/{n}": {"key": n, "name": n, "kind": "box"} for n in ("a", "b", "c")}
    found = usd_world.clips(str(scene), owners, reach=0.1)
    assert found["clips"] == []
    assert [(g["a"]["key"], g["b"]["key"]) for g in found["gaps"]] == [("a", "b")]
    assert found["gaps"][0]["gap_m"] == pytest.approx(0.03, abs=0.002)


def someone_elses_scene(path: Path) -> None:
    """A Y-up scene in centimeters: a table and a chair under a Scope, and a material scope."""
    stage = Usd.Stage.CreateNew(str(path))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
    UsdGeom.SetStageMetersPerUnit(stage, 0.01)
    root = UsdGeom.Xform.Define(stage, "/Room")
    stage.SetDefaultPrim(root.GetPrim())
    UsdGeom.Scope.Define(stage, "/Room/Furniture")
    for name, x in (("table", 100.0), ("chair", -100.0)):
        xform = UsdGeom.Xform.Define(stage, f"/Room/Furniture/{name}")
        xform.AddTranslateOp().Set(Gf.Vec3d(x, 50, 0))
        cube = UsdGeom.Cube.Define(stage, f"/Room/Furniture/{name}/top")
        cube.CreateSizeAttr(100.0)
        UsdPhysics.CollisionAPI.Apply(cube.GetPrim())
    UsdGeom.Scope.Define(stage, "/Room/Looks")
    stage.GetRootLayer().Save()


def test_an_import_offers_each_prim_turned_z_up_in_meters_and_a_move_is_an_override(tmp_path, cache):
    source = tmp_path / "room.usda"
    someone_elses_scene(source)
    meta = usd_world.prepare_import(str(source), tmp_path / "import")
    by_prim = {p["prim"]: p for p in meta["prims"]}
    assert set(by_prim) == {"Furniture/table", "Furniture/chair"}
    # (100 cm, 50 cm up in Y) -> (1 m, 0, 0.5 m up in Z)
    assert by_prim["Furniture/table"]["origin"]["position"] == pytest.approx([1, 0, 0.5])
    assert by_prim["Furniture/table"]["size"] == pytest.approx([1, 1, 1])
    assert (tmp_path / "import" / "display.glb").stat().st_size > 0
    table = by_prim["Furniture/table"]
    item = {"id": "t", "name": "table", "kind": "usd", "floor": "ground", "params": {"import": "room", "prim": table["prim"], "node": table["node"], "origin": table["origin"]}}
    quarter = [0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)]
    imported = {**meta, "prims": [p["prim"] for p in meta["prims"]], "id": "room", "items": [{"prim": "Furniture/table", "item": item, "pos": [3, 0, 0.5], "quat": quarter, "scale": [1, 1, 1]}]}
    scene = tmp_path / "scene.usda"
    usd_world.write_scene(world([], imports=[imported]), scene, cache)
    stage = Usd.Stage.Open(str(scene))
    moved = UsdGeom.XformCache().GetLocalToWorldTransform(stage.GetPrimAtPath("/test_world/Room/Furniture/table"))
    assert list(moved.ExtractTranslation()) == pytest.approx([3, 0, 0.5])
    # the chair has no item any more: deleted
    assert not stage.GetPrimAtPath("/test_world/Room/Furniture/chair").IsActive()
    # read back: the same item, at its new pose
    found = usd_world.inspect(str(scene))
    (kept,) = found["imports"][0]["items"]
    assert kept["position"] == pytest.approx([3, 0, 0.5])
    assert kept["rotation"] == pytest.approx(quarter, abs=1e-6)


def test_an_imports_colliders_are_drawn_per_prim_node_even_ones_never_shown(tmp_path):
    source = tmp_path / "room.usda"
    someone_elses_scene(source)
    stage = Usd.Stage.Open(str(source))
    # a collision-only mesh (guide purpose, see-through): not in the look, but in the colliders, as its convex hull
    hidden = UsdGeom.Mesh.Define(stage, "/Room/Furniture/table/collision/c0")
    hidden.CreatePointsAttr([(0, 0, 0), (40, 0, 0), (0, 40, 0), (0, 0, 40), (10, 10, 10)])
    hidden.CreateFaceVertexCountsAttr([3, 3, 3, 3])
    hidden.CreateFaceVertexIndicesAttr([0, 2, 1, 0, 1, 3, 0, 3, 2, 1, 2, 3])
    hidden.CreatePurposeAttr(UsdGeom.Tokens.guide)
    UsdPhysics.CollisionAPI.Apply(hidden.GetPrim())
    # one switched off collides with nothing
    off = UsdGeom.Cube.Define(stage, "/Room/Furniture/chair/off")
    UsdPhysics.CollisionAPI.Apply(off.GetPrim()).CreateCollisionEnabledAttr(False)
    stage.GetRootLayer().Save()
    meta = usd_world.prepare_import(str(source), tmp_path / "import")
    nodes = {p["prim"]: p["node"] for p in meta["prims"]}
    assert usd_world.import_colliders(tmp_path / "import") == {"prims": 2, "colliders": 3}
    import trimesh

    scene = trimesh.load(tmp_path / "import" / "collision.glb", force="scene")
    def node_points(node):
        return np.concatenate([
            trimesh.transform_points(scene.geometry[g].vertices, scene.graph.get(f)[0])
            for f in scene.graph.nodes_geometry if f.startswith(f"{node}_")
            for g in [scene.graph.get(f)[1]]
        ])
    # the table's: its 1 m top and the tetrahedron (its inner point dropped), in the table's frame (Z up, meters)
    table = node_points(nodes["Furniture/table"])
    assert len(table) == 8 + 4
    assert table.max(axis=0) == pytest.approx([0.5, 0.5, 0.5])
    assert usd_world.import_colliders(tmp_path / "import")["colliders"] == 3
    # a new import of the file drops the old colliders
    usd_world.prepare_import(str(source), tmp_path / "import")
    assert not (tmp_path / "import" / "collision.glb").exists()


def test_a_moved_import_follows_its_file_when_the_file_moves_the_prim_later(tmp_path, cache):
    source = tmp_path / "room.usda"
    someone_elses_scene(source)
    meta = usd_world.prepare_import(str(source), tmp_path / "import")
    table = next(p for p in meta["prims"] if p["prim"] == "Furniture/table")
    item = {"id": "t", "name": "table", "kind": "usd", "floor": "ground", "position": [1, 0, 2.5], "rotation": IDENTITY,
            "params": {"import": "room", "prim": table["prim"], "node": table["node"], "origin": table["origin"]}}
    # lifted 2 m, as World Builder lifts an import onto its floor
    imported = {**meta, "prims": [p["prim"] for p in meta["prims"]], "id": "room", "items": [{"prim": "Furniture/table", "item": item, "pos": [1, 0, 2.5], "quat": IDENTITY, "scale": [1, 1, 1]}]}
    scene = tmp_path / "scene.usda"
    usd_world.write_scene(world([], imports=[imported]), scene, cache)
    # the file the scene references moves the table 50 cm along its x afterwards
    src = Usd.Stage.Open(meta["file"])
    UsdGeom.Xformable(src.GetPrimAtPath("/Room/Furniture/table")).GetOrderedXformOps()[0].Set(Gf.Vec3d(150, 50, 0))
    src.GetRootLayer().Save()
    stage = Usd.Stage.Open(str(scene))
    now = UsdGeom.XformCache().GetLocalToWorldTransform(stage.GetPrimAtPath("/test_world/Room/Furniture/table"))
    assert list(now.ExtractTranslation()) == pytest.approx([1.5, 0, 2.5])
    (kept,) = usd_world.inspect(str(scene))["imports"][0]["items"]
    assert kept["position"] == pytest.approx([1.5, 0, 2.5])
    assert kept["origin"]["position"] == pytest.approx([1.5, 0, 0.5])
    # a file written when the move baked the whole pose: the item's own record still gives its move
    baked = Usd.Stage.Open(str(scene))
    prim = baked.GetPrimAtPath("/test_world/Room/Furniture/table")
    xformable = UsdGeom.Xformable(prim)
    xformable.ClearXformOpOrder()
    xformable.AddTransformOp(opSuffix="dim_world_builder").Set(Gf.Matrix4d(1.0).SetTranslate(Gf.Vec3d(1, 0, 2.5)))
    holder = baked.GetPrimAtPath("/test_world/Room")
    record = json.loads(holder.GetCustomDataByKey("dim_world_builder:import"))
    del record["moves"]
    holder.SetCustomDataByKey("dim_world_builder:import", json.dumps(record))
    baked.GetRootLayer().Save()
    (kept,) = usd_world.inspect(str(scene))["imports"][0]["items"]
    assert kept["position"] == pytest.approx([1.5, 0, 2.5])


def test_a_scene_world_builder_didnt_write_is_offered_as_imported_prims(tmp_path):
    source = tmp_path / "room.usda"
    someone_elses_scene(source)
    found = usd_world.inspect(str(source))
    assert found["project"] is None
    assert sorted(found["others"]) == ["Furniture/chair", "Furniture/table"]
    json.dumps(found)
