"""The spline builder's command line, what the backend runs (uv run --project cooker python -m spline_builder.cli ...):

    build  [--levels low,medium,high] [--no-log]  < spec.json  > result.json     the network built (network.build)
    usd    OUT.usda [--materials MATS.json]       < spec.json                    as USD (usda.write)
    check                                         < spec.json  > report.json     open edges per level only
    mjcf   [--level low]                          < spec.json  > fragment.json   MuJoCo collision: {"asset", "worldbody"} xml

spec.json: the network spec (network.py's docstring); result.json: {"levels": {level: {"meshes", "triangles",
"vertices", "open_edges"}}, "log"}. Exit code 2 when any level has open edges (a crack or T-junction).
"""
from __future__ import annotations

import argparse
import json
import sys

from .network import build
from .usda import write


def mjcf(meshes, depth=0.3, prefix="spline"):
    """The ground as MuJoCo collision: a convex prism per ground triangle seen from above (its top the triangle, its
    bottom `depth` under its lowest corner), inline meshes; paint, decals and vertical faces left out."""
    assets, geoms = [], []
    k = 0
    for m in meshes:
        if m["overlay"]:
            continue
        P = m["positions"]
        for t in range(len(P) // 9):
            tri = [P[9 * t + 3 * i: 9 * t + 3 * i + 3] for i in range(3)]
            (ax, ay, _), (bx, by, _), (cx, cy, _) = tri
            if abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) < 2e-4:
                continue  # a curb's face (or a sliver) seen edge-on from above: its neighbours' prisms hold it
            zb = min(p[2] for p in tri) - depth
            verts = tri + [[p[0], p[1], zb] for p in tri]
            name = f"{prefix}_{k}"
            assets.append(f'<mesh name="{name}" vertex="{" ".join(f"{v:.4f}" for p in verts for v in p)}"/>')
            geoms.append(f'<geom name="{name}" type="mesh" mesh="{name}" contype="1" conaffinity="1" group="3" rgba="0.5 0.5 0.5 0"/>')
            k += 1
    return {"asset": "\n".join(assets), "worldbody": "\n".join(geoms), "geoms": k}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="spline_builder", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--levels")
    b.add_argument("--no-log", action="store_true")
    u = sub.add_parser("usd")
    u.add_argument("out")
    u.add_argument("--materials")
    sub.add_parser("check")
    mj = sub.add_parser("mjcf")
    mj.add_argument("--level", default="low")
    a = ap.parse_args(argv)
    spec = json.loads(sys.stdin.read())
    if getattr(a, "levels", None):
        spec["levels"] = a.levels.split(",")
    if a.cmd == "mjcf":
        spec["levels"] = [a.level]
        r = build(spec, with_log=False)
        sys.stdout.write(json.dumps(mjcf(r["levels"][a.level]["meshes"])) + "\n")
        return 0
    if a.cmd == "check":
        r = build(spec, with_log=False)
        report = {lv: {"open_edges": len(v["open_edges"]), "triangles": v["triangles"]} for lv, v in r["levels"].items()}
        sys.stdout.write(json.dumps(report) + "\n")
        return 2 if any(v["open_edges"] for v in report.values()) else 0
    r = build(spec, with_log=not getattr(a, "no_log", False))
    if a.cmd == "usd":
        mats = json.loads(open(a.materials).read()) if a.materials else None
        write(a.out, r, mats)
        sys.stdout.write(json.dumps({"out": a.out, "levels": {lv: v["triangles"] for lv, v in r["levels"].items()}}) + "\n")
    else:
        sys.stdout.write(json.dumps(r, separators=(",", ":")) + "\n")
    return 2 if any(v["open_edges"] for v in r["levels"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
