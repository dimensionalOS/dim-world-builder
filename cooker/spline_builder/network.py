"""A spline network from its JSON spec (what the World Builder editor saves in a project as `splines`): paths of a
kind (road, sidewalk) with their control points and per-band widths along their length, junction / node pieces,
end-to-end joins, sidewalks attached to a road's curb; built into one welded mesh per detail level, with the step
log and the watertight check.

    from spline_builder.network import build
    result = build(spec)            # {"levels": {level: {"meshes": [...], "open_edges": [...]}}, "materials", "log"}

The spec (all lengths in metres, the plan in x / y, z up):

    {"version": 1,
     "levels": ["low", "medium", "high"],                       # optional, default all three
     "paths": [{"id": "main", "kind": "road",
                "points": [[x, y], ...],                        # control points: a Catmull-Rom spline through them
                "z": 0.0,                                       # or [z per point] (linear along the path)
                "profile": {"lanes": [[3.3], [3.3]],            # right half's lane widths, then the left's
                            "two_way": true,
                            "sides": [{"parking": 2.4, "bike": 0, "shoulder": 0,
                                       "curb": {"kind": "gutter" | "lip", "height": 0.15}  # or null: no curb
                                       }, {...}]},
                "widths": [{"at": 12.0, "side": 0, "band": "parking", "value": 1.0}, ...]},  # a width profile
               {"id": "walk", "kind": "sidewalk", "points": [...],
                "profile": {"width": [2.2, 2.2],                # right, left of the path
                            "edges": [{"kind": "open" | "curb", "height": 0.15}, {...}]},
                "widths": [{"at": 0.0, "side": 0, "value": 2.2}, ...]}],
     "nodes": [{"id": "j1", "at": [x, y], "radius": 4.57,
                "arms": [{"path": "main", "end": "start" | "end"}, ...]}],
     "joins": [{"a": "main", "a_end": "end", "b": "next", "b_end": "start"}],
     "attach": [{"road": "main", "side": "right" | "left", "width": 4.4, "id": "main_walk_r"}]}

A path end listed in a node runs to that node's mouth (its end snapped onto it, blended back over 20x the move);
a join closes the seam between two path ends the same way; an attach lays a sidewalk along that road side's curb
back (and round the curb returns of the nodes at its ends), its street edge the curb's own vertices. A width
profile changes one band of one side along the path (linear between its keys; a road's bands: lane (each lane
of that side), parking, bike, shoulder; a sidewalk's: its half width on that side); the junction mouths take
each arm's width at its end.
"""
from __future__ import annotations

import numpy as np

from . import road_kit as rk
from . import sidewalk_kit as sk
from . import spline_kit as core

LEVELS = ("low", "medium", "high")


def _road_profile(p):
    sides = []
    for s in p.get("sides", [{}, {}]):
        c = s.get("curb")
        curb = (c.get("kind", "gutter"), float(c.get("height", 0.15))) if c else None
        sides.append(rk.Side(parking=float(s.get("parking", 0)), bike=float(s.get("bike", 0)), shoulder=float(s.get("shoulder", 0)),
                             curb=curb, ramp=float(s.get("ramp", 0))))
    lanes = p.get("lanes", [[3.3], [3.3]])
    return rk.Profile(lanes, sides, bool(p.get("two_way", True)))


def _walk_profile(p):
    edges = []
    for e in p.get("edges", [{}, {}]):
        kind = e.get("kind", "open")
        edges.append(sk.Edge(kind, ("gutter", float(e.get("height", 0.15))), bool(e.get("gutter", True)), float(e.get("ramp", 0))))
    w = p.get("width", [1.5, 1.5])
    return sk.WalkProfile((float(w[0]), float(w[1])), edges)


def _width_keys(path_spec, side, band):
    keys = [(float(k["at"]), float(k["value"])) for k in path_spec.get("widths", []) if int(k.get("side", 0)) == side and k.get("band", "half") == band]
    return sorted(keys)


def profile_at(path_spec, kind):
    """The path's profile as a function of arclength s: its base profile with each width profile's band applied."""
    base = path_spec.get("profile", {})

    def at(s):
        if kind == "sidewalk":
            p = dict(base)
            w = list(p.get("width", [1.5, 1.5]))
            for side in (0, 1):
                k = _width_keys(path_spec, side, "half")
                if k:
                    w[side] = float(np.interp(s, [a for a, _ in k], [v for _, v in k]))
            p["width"] = w
            return _walk_profile(p)
        p = {**base, "sides": [dict(x) for x in base.get("sides", [{}, {}])], "lanes": [list(x) for x in base.get("lanes", [[3.3], [3.3]])]}
        for side in (0, 1):
            for band in ("parking", "bike", "shoulder"):
                k = _width_keys(path_spec, side, band)
                if k:
                    p["sides"][side][band] = float(np.interp(s, [a for a, _ in k], [v for _, v in k]))
            k = _width_keys(path_spec, side, "lane")
            if k:
                v = float(np.interp(s, [a for a, _ in k], [v for _, v in k]))
                p["lanes"][side] = [v] * len(p["lanes"][side])
        return _road_profile(p)
    return at


def _flip(prof):
    """A profile seen from its path's other end: its sides (and lanes) swapped."""
    if isinstance(prof, rk.Profile):
        q = rk.Profile([prof.lanes[1], prof.lanes[0]], [prof.sides[1], prof.sides[0]], prof.two_way, prof.crown, prof.gutter_dip, prof.paint)
        return q
    return sk.WalkProfile((prof.width[1], prof.width[0]), [prof.edges[1], prof.edges[0]], prof.cross)


def _counts_max(at, length, level):
    """A path's point counts: the most any of its rows needs (its widest), so every row weld."""
    best = None
    for s in np.linspace(0, length, 12):
        c = at(s).counts(level)
        if best is None:
            best = c
        else:
            best = {k: [max(x, y) for x, y in zip(best[k], c[k])] for k in best}
    return best


def _flip_counts(c):
    return {k: v[::-1] for k, v in c.items()}


def build_level(spec, level, pool=None):
    pool = pool or core.Pool()
    paths = {p["id"]: p for p in spec.get("paths", [])}
    z_of = {}
    geo = {}
    for pid, p in paths.items():
        pts = np.asarray(p["points"], float)
        path = core.Path2.spline(pts) if len(pts) > 2 else core.Path2.line(pts[0], pts[-1])
        zz = p.get("z", 0.0)
        if isinstance(zz, (list, tuple)):
            # heights per control point, carried along the path by its nearest control point's arclength
            sk_ = [0.0] + list(np.cumsum(np.linalg.norm(np.diff(pts, axis=0), axis=1)))
            sk_ = np.array(sk_) * (path.length / max(sk_[-1], 1e-9))
            z_of[pid] = (sk_, np.asarray(zz, float))
        else:
            z_of[pid] = float(zz)
        at = profile_at(p, p.get("kind", "road"))
        geo[pid] = {"path": path, "at": at, "kind": p.get("kind", "road"), "counts": _counts_max(at, path.length, level)}

    def z_base_for(pid):
        zf = z_of[pid]
        path = geo[pid]["path"]
        if isinstance(zf, float):
            return lambda xy: np.full(len(np.atleast_2d(xy)), zf)

        def z(xy):
            s, _, _ = _project(path, np.atleast_2d(xy))
            return np.interp(s, zf[0], zf[1])
        return z

    # nodes: each from its arms' end profiles
    made = {}
    for n in spec.get("nodes", []):
        arms, keys = [], []
        c0 = np.asarray(n["at"], float)
        for a in n["arms"]:
            g = geo[a["path"]]
            path = g["path"]
            at_start = a.get("end", "start") == "start"
            s_end = 0.0 if at_start else path.length
            u = path.tangent(min(s_end + 3.0, path.length) if at_start else max(s_end - 3.0, 0.0))[0] * (1 if at_start else -1)
            prof = g["at"](s_end)
            cnt = g["counts"]
            if not at_start:
                prof, cnt = _flip(prof), _flip_counts(cnt)
            arms.append(core.Arm(u, prof, float(n.get("radius", 4.57)), name=f"{a['path']}:{a.get('end', 'start')}", origin=c0, counts=cnt))
            keys.append((a["path"], a.get("end", "start")))
        z_node = z_base_for(n["arms"][0]["path"])
        j = core.junction(pool, c0, arms, level, z_node, name=n.get("id", "node"))
        for (pid, end), m in zip(keys, j["mouths"]):
            made[(pid, end)] = (m, n, j)
    # paths: from mouth to mouth (or their own ends), the ends snapped on
    strips = {}
    for pid, g in geo.items():
        path, at, cnt = g["path"], g["at"], g["counts"]
        a0, a1 = 0.0, path.length
        m0, m1 = made.get((pid, "start")), made.get((pid, "end"))
        if m0:
            a0 = float(np.clip(_project(path, m0[0]["xyz"][:, :2].mean(0)[None])[0][0], 0, path.length))
        if m1:
            a1 = float(np.clip(_project(path, m1[0]["xyz"][:, :2].mean(0)[None])[0][0], 0, path.length))
        if a1 - a0 < 0.3:
            pool.step("skip", piece=pid, why=f"{a1 - a0:.2f} m between its ends")
            continue
        sub = core.Path2(np.r_[path.at(a0), path.xy[(path.s > a0) & (path.s < a1)], path.at(a1)])
        zb = z_base_for(pid)
        st = core.extrude(sub, lambda s, at=at, a0=a0, cnt=cnt: at(a0 + s).section(level, cnt), level, zb, name=pid, s0=a0)
        if m0:
            core.snap(st, "start", m0[0]["xyz"])
        if m1:
            core.snap(st, "end", m1[0]["xyz"][::-1])
        st["first"] = m0[0]["ids"] if m0 else None
        st["last"] = m1[0]["ids"][::-1] if m1 else None
        st["at"] = at
        strips[pid] = st
    # joins between free ends
    for jn in spec.get("joins", []):
        a, b = strips.get(jn["a"]), strips.get(jn["b"])
        if a is None or b is None:
            continue
        core.join(a, b, name=f"{jn['a']}+{jn['b']}", ends=(jn.get("a_end", "end"), jn.get("b_end", "start")))
        a.setdefault("joined", []).append((jn.get("a_end", "end"), b, jn.get("b_end", "start")))
    order = list(strips)
    for pid in order:
        st = strips[pid]
        first, last = st["first"], st["last"]
        for other in strips.values():
            for (end_a, b, end_b) in other.get("joined", []):
                if b is st and other.get("ids") is not None:
                    shared = other["ids"][-1] if end_a == "end" else other["ids"][0]
                    if end_b == "start":
                        first = shared
                    else:
                        last = shared
        core.emit(pool, st, first=first, last=last)
        if geo[pid]["kind"] == "road":
            rk.paint(pool, st, lambda s, at=st["at"]: at(s), (bool(st["first"]), bool(st["last"])), (False, False))
    # sidewalks along curbs
    for att in spec.get("attach", []):
        st = strips.get(att["road"])
        if st is None:
            continue
        side = att.get("side", "right")
        col_name = ("R_" if side == "right" else "L_") + "back"
        if col_name not in st["names"]:
            continue
        ic = st["names"].index(col_name)
        ids = [r[ic] for r in st["ids"]]
        if side == "left":
            ids = ids[::-1]
        xyz = np.array([pool.V[i] for i in ids])
        w = float(att.get("width", 3.0))
        sk.along_network(pool, [(ids, xyz, -1)], lambda k: sk.WalkProfile((w / 2, w / 2), (sk.Edge("joined"), sk.Edge())), level, name=att.get("id", f"{att['road']}_{side}_walk"))
    return pool


def _project(path, pts):
    """Arclength, offset, distance of points onto a path (its polyline)."""
    a, d = path.xy[:-1], np.diff(path.xy, axis=0)
    l2 = np.maximum((d * d).sum(1), 1e-12)
    t = np.clip(((pts[:, None, :] - a[None]) * d[None]).sum(2) / l2[None], 0, 1)
    q = a[None] + t[..., None] * d[None]
    dist = np.linalg.norm(pts[:, None, :] - q, axis=2)
    k = dist.argmin(1)
    i = np.arange(len(pts))
    s = path.s[k] + t[i, k] * np.sqrt(l2[k])
    return s, None, dist[i, k]


def meshes(pool, world_uv=("asphalt", "gutter")):
    """The pool as one mesh per look, unindexed triangles (each corner its own position, uv and weld id): what a
    three.js BufferGeometry takes. uv in metres (a material divides by its tile); world_uv looks in plan xy."""
    out = {}
    V = np.asarray(pool.V, float) if pool.V else np.zeros((0, 3))
    for (a, b, c, lk), st in zip(pool.F, pool.ST):
        m = out.setdefault(lk, {"look": lk, "positions": [], "uvs": [], "ids": []})
        for q, s_ in zip((a, b, c), st):
            m["positions"] += [round(float(x), 4) for x in V[q]]
            m["uvs"] += [round(float(x), 4) for x in (V[q][:2] if lk in world_uv else s_)]
            m["ids"].append(int(q))
    for m in out.values():
        m["triangles"] = len(m["ids"]) // 3
        m["overlay"] = core.is_overlay(m["look"])
    return list(out.values())


def build(spec, with_log=True):
    """Every requested level: meshes per look, the cracks found (open_inside: edges with a crack or T-junction,
    as their two end points), triangle counts; the step log of the first level."""
    levels = spec.get("levels") or list(LEVELS)
    result = {"levels": {}, "log": None}
    for lv in levels:
        pool = build_level(spec, lv)
        bad = pool.open_inside()
        result["levels"][lv] = {"meshes": meshes(pool), "triangles": len(pool.F), "vertices": len(pool.V),
                                "open_edges": [[[round(float(x), 3) for x in pool.V[a]], [round(float(x), 3) for x in pool.V[b]]] for a, b in bad]}
        if with_log and result["log"] is None:
            result["log"] = _plain(pool.log)
    return result


def _plain(o):
    if isinstance(o, dict):
        return {k: _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if isinstance(o, np.ndarray):
        return _plain(o.tolist())
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    return o
