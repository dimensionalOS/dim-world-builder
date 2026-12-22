"""The sidewalk kind on the spline core (spline_kit.py): a walkway, independent of any road, swept along its own path
network, with plazas as its nodes. Only a profile class and its edge rules; everything else is the core's.

    side = Edge("curb", curb=("vertical", 0.15))       # this edge drops to a road beside it; Edge() meets the ground
    prof = WalkProfile(width=(2.2, 2.2), edges=(side, Edge()))
    s = extrude(Path2.spline(ctrl), lambda t: prof.section(level), level, z_base); emit(pool, s)
    j = junction(pool, c, [Arm(u, prof, R=1.5), ...], level, z_base)          # a plaza: its corners carry the curbs

The walkway's surface is the core (look slab: its scored joints are in the slab texture, street_looks); it falls
2% toward a curbed edge (ADA 403.3: cross slope at most 1:48, drained to the street). An edge is:
  open    the walkway meets the ground (a lawn, a building's line): nothing past its edge;
  joined  the walkway's edge is another network's edge (a road's curb back): nothing of its own past it, its
          vertices that network's (core.extrude_along, snap_edge, emit share);
  curb    the walkway's edge is a curb's back: the curb's top, its face, its foot and (with a gutter) the gutter's
          outer edge, at the road's level beside it; a ramp lowers it (0..1) and the walkway slopes down to it
          over RAMP_RUN (ADA 405.2: 1:12).
"""
from __future__ import annotations

import numpy as np

from .spline_kit import *  # noqa: F401,F403
from .spline_kit import STEP

GUTTER_W, CURB_TOP_W, ROLLED_RUN, RAMP_RUN = 0.30, 0.15, 0.10, 1.2  # as road_kit's: the same SF curb
CROSS_SLOPE = 0.02  # ADA 403.3: at most 1:48 (2.08%); toward the street


class Edge:
    def __init__(self, kind="open", curb=("vertical", 0.15), gutter=True, ramp=0.0):
        self.kind = kind
        self.curb = curb if kind == "curb" else None
        self.gutter = bool(gutter and kind == "curb")
        self.ramp = ramp

    def spec(self):
        return {k: v for k, v in self.__dict__.items() if v not in (0, 0.0, None, False)}


class WalkProfile:
    """A walkway: its width either side of its path (right, left), its two edges, the cross slope (falling toward a
    curbed edge, else to the right)."""

    def __init__(self, width=(1.5, 1.5), edges=(None, None), cross_slope=CROSS_SLOPE):
        self.width = tuple(width) if isinstance(width, (tuple, list)) else (width / 2, width / 2)
        self.edges = [e or Edge() for e in edges]
        self.cross = cross_slope
        self.half = self.width
        low = ("curb", "joined")
        fall = 0 if self.edges[0].kind in low or self.edges[1].kind not in low else 1
        self.fall = fall  # the side the walkway drains to

    def z_at(self, o):
        """The walkway's height over its high edge at signed offset o (left +): a straight cross slope."""
        lo, hi = -self.width[0], self.width[1]
        t = (o - lo) / max(hi - lo, 1e-9)
        return self.cross * (hi - lo) * (t if self.fall == 0 else 1 - t) - self.cross * (hi - lo)

    def counts(self, level):
        st = STEP[level]
        return {"core": [1 if st is None else max(1, int(np.ceil(w / st))) for w in self.width]}

    def side_points(self, level, k, counts=None):
        """Side k from the walkway's edge out: [name, offset from the edge (+ out), height over the edge, look]."""
        e = self.edges[k]
        if e.kind != "curb":
            return [["edge", 0.0, 0.0, None]]
        cls, h0 = e.curb
        h = h0 * (1 - e.ramp)
        face = (ROLLED_RUN if cls == "rolled" else 0.0) * (1 - e.ramp)
        P = [["edge", 0.0, 0.0, "curb"], ["top_front", CURB_TOP_W - face, 0.0, "curb"], ["foot", CURB_TOP_W, -h, "gutter" if e.gutter else None]]
        if level != "low":
            P.insert(1, ["round0", ROUND_OFF, -0.001, "curb"])
        if e.gutter:
            P.append(["gut_out", CURB_TOP_W + GUTTER_W, -h, None])
        if e.ramp > 0:
            for p in P:
                if p[3] == "curb":
                    p[3] = "ramp"
        return P

    def section(self, level, counts=None):
        c = counts or self.counts(level)
        out = []
        n_r, n_l = c["core"]
        side_r = self.side_points(level, 0)
        side_l = self.side_points(level, 1)
        lift = lambda k, o: -self.edges[k].curb[1] * self.edges[k].ramp * max(0.0, 1 - (self.width[k] - abs(o)) / RAMP_RUN) if self.edges[k].kind == "curb" and self.edges[k].ramp > 0 else 0.0
        for p in reversed(side_r[1:]):
            out.append([f"R_{p[0]}", -(self.width[0] + p[1]), self.z_at(-self.width[0]) + p[2] + lift(0, self.width[0]), None])
        for i in range(n_r, 0, -1):
            o = -self.width[0] * i / n_r
            out.append([f"R_{'edge' if i == n_r else f'w{i}'}", o, self.z_at(o) + lift(0, o), None])
        out.append(["axis", 0.0, self.z_at(0.0), None])
        for i in range(1, n_l + 1):
            o = self.width[1] * i / n_l
            out.append([f"L_{'edge' if i == n_l else f'w{i}'}", o, self.z_at(o) + lift(1, o), None])
        for p in side_l[1:]:
            out.append([f"L_{p[0]}", self.width[1] + p[1], self.z_at(self.width[1]) + p[2] + lift(1, self.width[1]), None])
        # looks: the walkway's spans slab; past an edge the side's own (right side reversed)
        looks_r = [p[3] for p in side_r]
        nr_side = len(side_r) - 1
        for i in range(len(out) - 1):
            if i < nr_side:
                out[i][3] = looks_r[nr_side - 1 - i]
            elif out[i][0].startswith("L_") and out[i][0][2:] in [p[0] for p in side_l] and out[i][0] != "L_w":
                j = [p[0] for p in side_l].index(out[i][0][2:])
                out[i][3] = side_l[j][3] if j < len(side_l) - 1 else None
            else:
                out[i][3] = "slab"
        out[-1][3] = None
        return out

    # the spline core's profile protocol
    core_look = "slab"

    def core_end(self, k):
        return "edge"

    def side_section(self, level, k, counts=None):
        return self.side_points(level, k)

    def edge_kind(self, k):
        return "hard" if self.edges[k].kind == "curb" else "open"

    def carry_end(self, k):
        return self.side_points("low", k)[-1][0]

    def outer(self, k):
        return (0.0, 0.0)

    def describe(self, k):
        return self.edges[k].spec()


ROUND_OFF = 0.02  # the curb's back edge rounded over 2 cm (as road_kit's ROUND_R)


def along_network(pool, hosts, profile_for, level, error=None, t=1.0, name="walk", level_z=None, weld_xy=0.0):
    """A sidewalk network laid along another network's hard edges (a road's curb backs): hosts is a list of
    (ids, xyz, side) columns in order along the edge (a street's side, the junction corner it runs into, the next
    street's side), side +1 when the walk lies on the column's left. Columns that share their end vertex are one
    run: one walk strip along it (extrude_along: past a bend's centre its far edge fans to the corner of its offset
    line, the building's corner, so two streets' sidewalks never overlap there), placed from data with an optional
    error(k, xyz rows) -> moved rows (a test of the join), its edge snapped onto the column (snap_edge, fraction
    t), then emitted with the column's vertices as its edge (share). profile_for(k) gives run k's walk profile
    (its right edge the joined one). level_z(xy): the walk's own level, from which it dips into a curb ramp (the
    road's lowered curb back) and climbs back over 1.2 m. Returns the strips."""
    runs = []
    for ids, xyz, side in hosts:
        if runs and runs[-1][0][-1] == ids[0] and runs[-1][2] == side:
            runs[-1] = (runs[-1][0] + list(ids[1:]), np.r_[runs[-1][1], np.asarray(xyz)[1:]], side)
        else:
            runs.append((list(ids), np.asarray(xyz), side))
    strips = []
    for k, (ids, xyz, side) in enumerate(runs):
        prof = profile_for(k)
        # a width profile: profile_for(k) may be a function of the arclength along the run (the walk's own width
        # changes, the curb it is joined to does not); its point counts are those at the run's start
        at = prof if callable(prof) else (lambda s_, p=prof: p)
        L = float(np.sum(np.linalg.norm(np.diff(np.asarray(xyz)[:, :2], axis=0), axis=1))) if len(xyz) > 1 else 0.0
        cs = [at(x).counts(level) for x in np.linspace(0, L, 8)]
        cnt = {kk: [max(c[kk][i] for c in cs) for i in range(len(cs[0][kk]))] for kk in cs[0]}  # the widest row's
        sec0 = at(0.0).section(level, cnt)
        col = [q[0] for q in sec0].index("R_edge")
        st = extrude_along(xyz, lambda s_, a=at, c=cnt: a(s_).section(level, c), level, name=f"{name}{k}", side=side, edge_col=col, level_z=level_z, weld_xy=weld_xy)
        if error is not None:
            st["xyz"] = [error(k, r) for r in st["xyz"]]
        st["host_ids"] = [ids[i] for i in st["kept"]]
        st["edge_col"] = col
        snap_edge(st, col, xyz, t)
        emit(pool, st, share=(col, st["host_ids"]) if t >= 1 else None)
        strips.append(st)
    pool.step("along", piece=name, strips=len(strips))
    return strips
