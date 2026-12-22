"""spline_builder: every kind of piece joins without a crack at every level, a crack is caught, the API's answers
have their shapes, and USD and MuJoCo come out.

uv run --project cooker python cooker/test_spline_builder.py
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np

from spline_builder import road_kit as rk
from spline_builder import sidewalk_kit as sk
from spline_builder import spline_kit as core
from spline_builder.cli import mjcf
from spline_builder.network import build
from spline_builder.usda import write

LEVELS = ("low", "medium", "high")
FLAT = lambda xy: np.zeros(len(np.atleast_2d(xy)))  # noqa: E731
GUTTER, LIP = rk.Side(parking=2.2, curb=("gutter", 0.15)), rk.Side(parking=2.2, curb=("lip", 0.08))


def road(right=GUTTER, left=GUTTER):
    return rk.Profile(([3.3], [3.3]), (right, left))


def test_straight_and_curve():
    for lv in LEVELS:
        for path in (core.Path2.line((0, 0), (12, 0)), core.Path2.arc((0, 30), 30, -np.pi / 2, -1.0), core.Path2.spline([(0, 0), (12, 1), (24, 6)])):
            pool = core.Pool()
            s = core.emit(pool, core.extrude(path, lambda t: road().section(lv), lv, FLAT))
            rk.paint(pool, s, road())
            assert pool.open_inside() == [], (lv, path.kind)


def test_junctions_from_their_arms():
    for lv in LEVELS:
        for degs, profs in (([0, 90, 180, 270], [road()] * 4), ([0, 90, 180], [road(), road(LIP, GUTTER), road(rk.Side(), rk.Side())]),
                            ([0, 145, 215], [road()] * 3), ([0, 90], [road()] * 2)):
            pool = core.Pool()
            arms = [core.Arm((np.cos(np.radians(a)), np.sin(np.radians(a))), p, 4.57) for a, p in zip(degs, profs)]
            j = core.junction(pool, (0, 0), arms, lv, FLAT)
            for k, a in enumerate(arms):
                m = j["mouths"][k]
                s = core.extrude(core.Path2.line(m["s"] * a.u, (m["s"] + 8) * a.u), lambda t, a=a, m=m: a.profile.section(lv, m["counts"]), lv, FLAT)
                core.snap(s, "start", m["xyz"])
                core.emit(pool, s, first=m["ids"])
            assert pool.open_inside() == [], (lv, degs)


def test_join_closes_the_seam():
    pool = core.Pool()
    a = core.extrude(core.Path2.line((0, 0), (12, 0)), lambda t: road().section("medium"), "medium", FLAT)
    b = core.extrude(core.Path2.line((12.12, 0.22), (24, 0.8)), lambda t: road().section("medium"), "medium", lambda xy: FLAT(xy) + 0.04)
    r = core.join(a, b)
    assert r["before"]["gap_m"] > 0.1 and r["after"]["gap_m"] == 0 and r["after"]["height_m"] == 0
    core.emit(pool, a)
    core.emit(pool, b, first=a["ids"][-1])
    assert pool.open_inside() == []
    # the bodies stayed where they were put: a's start and b's end did not move
    assert np.allclose(a["xyz"][0][:, :2], core.extrude(core.Path2.line((0, 0), (12, 0)), lambda t: road().section("medium"), "medium", FLAT)["xyz"][0][:, :2])


def test_a_crack_is_caught():
    pool = core.Pool()
    core.emit(pool, core.extrude(core.Path2.line((0, 0), (10, 0)), lambda t: road().section("medium"), "medium", FLAT))
    core.emit(pool, core.extrude(core.Path2.line((10.01, 0), (20, 0)), lambda t: road().section("medium"), "medium", FLAT))
    assert len(pool.open_inside()) > 0


def test_sidewalk_on_its_own_and_along_a_curb():
    for lv in LEVELS:
        pool = core.Pool()
        p = sk.WalkProfile((2.2, 2.2), (sk.Edge("curb", ("gutter", 0.15)), sk.Edge()))
        core.emit(pool, core.extrude(core.Path2.spline([(0, 0), (8, 2), (16, 0)]), lambda t: p.section(lv), lv, FLAT))
        assert pool.open_inside() == []
        # a road with a sidewalk joined to its right curb's back: its edge is the curb's vertices
        pool = core.Pool()
        s = core.emit(pool, core.extrude(core.Path2.line((0, 0), (20, 0)), lambda t: road().section(lv), lv, FLAT))
        ic = s["names"].index("R_back")
        ids = [r[ic] for r in s["ids"]]
        w = sk.along_network(pool, [(ids, np.array([pool.V[i] for i in ids]), -1)], lambda k: sk.WalkProfile((2, 2), (sk.Edge("joined"), sk.Edge())), lv)
        assert w[0]["host_ids"] == ids and pool.open_inside() == []


SPEC = {"version": 1, "levels": ["low", "medium"],
        "paths": [{"id": "w", "kind": "road", "points": [[-40, 0], [-11, 0]], "profile": {"lanes": [[3.3], [3.3]], "sides": [{"parking": 2.2, "curb": {"kind": "gutter", "height": 0.15}}, {"curb": {"kind": "lip", "height": 0.08}}]}},
                  {"id": "e", "kind": "road", "points": [[11, 0], [40, 0]], "profile": {"lanes": [[3.3], [3.3]], "sides": [{"parking": 2.2, "curb": {"kind": "gutter", "height": 0.15}}, {"curb": {"kind": "gutter", "height": 0.15}}]},
                   "widths": [{"at": 0, "side": 0, "band": "parking", "value": 2.2}, {"at": 20, "side": 0, "band": "parking", "value": 0.6}]},
                  {"id": "n", "kind": "road", "points": [[0, 11], [0, 40]], "profile": {"lanes": [[3.3], [3.3]], "sides": [{"curb": {"kind": "gutter", "height": 0.15}}, {"curb": None}]}},
                  {"id": "walk", "kind": "sidewalk", "points": [[-40, 20], [-20, 25], [-5, 22]], "profile": {"width": [1.2, 1.2], "edges": [{"kind": "open"}, {"kind": "curb", "height": 0.15}]}}],
        "nodes": [{"id": "j", "at": [0, 0], "radius": 4.57, "arms": [{"path": "w", "end": "end"}, {"path": "e", "end": "start"}, {"path": "n", "end": "start"}]}],
        "attach": [{"road": "w", "side": "right", "width": 3.0}]}


def test_network_api_shapes():
    r = build(SPEC)
    assert set(r["levels"]) == {"low", "medium"}
    for lv in r["levels"].values():
        assert lv["open_edges"] == []
        for m in lv["meshes"]:
            assert len(m["positions"]) == 9 * m["triangles"] and len(m["uvs"]) == 6 * m["triangles"] and len(m["ids"]) == 3 * m["triangles"]
        looks = {m["look"] for m in lv["meshes"]}
        assert {"asphalt", "curb", "slab", "paint_white"} <= looks
    kinds = {s["kind"] for s in r["log"]}
    assert {"junction", "mouth", "extrude", "join", "patch", "along"} <= kinds
    json.dumps(r)  # plain JSON


def test_usd_and_mujoco():
    r = build(SPEC)
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "s.usda"
        write(out, r)
        text = out.read_text()
        assert 'variantSet "lod"' in text and 'def Mesh "asphalt"' in text
        frag = mjcf(r["levels"]["low"]["meshes"])
        assert frag["geoms"] > 0
        import mujoco

        xml = f'<mujoco><asset>{frag["asset"]}</asset><worldbody>{frag["worldbody"]}</worldbody></mujoco>'
        model = mujoco.MjModel.from_xml_string(xml)
        assert model.ngeom == frag["geoms"]


def test_authored_into_a_world():
    from pxr import Sdf, Usd, UsdGeom

    from spline_builder.usd_author import author

    stage = Usd.Stage.CreateInMemory()
    UsdGeom.Xform.Define(stage, "/World")
    r = author(stage, Sdf.Path("/World/splines"), SPEC)
    assert r["open_edges"] == 0 and r["collision"] > 0
    visual = stage.GetPrimAtPath("/World/splines/visual")
    assert visual.GetVariantSets().GetVariantSet("lod").GetVariantNames() == ["high", "low", "medium"]
    assert stage.GetPrimAtPath("/World/splines/visual/asphalt").IsValid()
    assert stage.GetPrimAtPath("/World/splines").GetCustomDataByKey("dim_world_builder:generated") == '"splines"'


def test_cli():
    here = Path(__file__).parent
    p = subprocess.run([sys.executable, "-m", "spline_builder.cli", "check"], input=json.dumps(SPEC), capture_output=True, text=True, cwd=here)
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout)["medium"]["open_edges"] == 0


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
