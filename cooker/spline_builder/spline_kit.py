"""The spline-network core: knows nothing about roads. A cross-section profile (named points across, each span a
look) swept along a path (line, arc, spline) as a strip; strips placed from data joined end to end by deforming
only their ends onto a shared row (seam-closing, the bodies stay put); node pieces (junctions, plazas, confluences)
made from their arms' mouth cross-sections; end caps; one welded vertex pool with a watertight check and a step
log (an animation replays it). Decals ride along a strip on its own points. A kind (road_kit: lanes, lines and
edge attachments; sidewalk_kit: walkways and plazas; later rivers) is only a profile class, its junction rules
(through the profile protocol below) and its materials.

The profile protocol (what extrude, junction and end_cap ask of a kind's profile):
    section(level, counts) -> [[name, offset (left +), height, look of the span to the next point]]
    counts(level) -> fixed point counts (so two profiles with the same counts blend, join and weld)
    half[k]            the line a node's corners turn on (k: 0 right, 1 left), e.g. a curb's foot, a bank's toe
    core_end(k)        the name of side k's first point past the core (where a node's patch rim runs)
    side_section(level, k, counts) -> side k's points from core_end(k) out (offsets from half[k])
    edge_kind(k)       "hard": a node's corner sweeps side k's points round a fillet; "open": the core's edge turns
    carry_end(k)       the last side point a hard corner always carries (past it only when both sides have more)
    outer(k)           (start offset, width) of the outermost band, fanned to the two bands' meeting at a corner
    core_look          the look of a node's patch

    pool = Pool()
    a = extrude(Path2.spline(ctrl), lambda s: prof.section(level), level, z_base)
    b = extrude(...); join(a, b); emit(pool, a); emit(pool, b, first=a["ids"][-1])
    j = junction(pool, c, [Arm(u, prof), ...], level, z_base)
    snap(s, "start", j["mouths"][k]["xyz"]); emit(pool, s, first=j["mouths"][k]["ids"])
"""
from __future__ import annotations

import numpy as np

STEP = {"low": None, "medium": 1.0, "high": 1.0}  # m between points across and along (None: corners and bends only)
ARC_DEG = 15.0  # low: one row per 15 degrees of turn
JOIN_SLOPE = 20.0  # a joined end bends at most 1 in 20 (5%): the blend runs 20x the end's mismatch, at most a third of the piece
OVERLAY_LOOKS = ("paint", "decal", "warning")
DECAL_UP = 0.005  # a decal riding a strip: over its surface by this, apart in the depth buffer


def unit(v):
    v = np.asarray(v, float)
    return v / np.maximum(np.linalg.norm(v, axis=-1, keepdims=True), 1e-12)


def left(v):
    v = np.asarray(v, float)
    return np.stack([-v[..., 1], v[..., 0]], -1)


def line_x(p, u, q, v):
    """Intersection of p + a u and q + b v: (point, a, b), or None when parallel."""
    den = u[0] * v[1] - u[1] * v[0]
    if abs(den) < 1e-9:
        return None
    w = q - p
    a = (w[0] * v[1] - w[1] * v[0]) / den
    b = (w[0] * u[1] - w[1] * u[0]) / den
    return p + a * u, a, b


def is_overlay(look):
    return look is not None and look.startswith(OVERLAY_LOOKS)


# ---------------------------------------------------------------------------------------------------- welded pool
class Pool:
    """One welded triangle mesh: vertices pooled to the millimetre (a vertex given twice is one vertex), triangles
    per look with their st (metres), every step logged (log: dicts; street_builder writes them as JSON lines)."""

    def __init__(self):
        self.key, self.V, self.F, self.ST, self.log = {}, [], [], [], []

    def v(self, p):
        p = np.asarray(p, float)
        k = tuple(np.round(p * 1000).astype(int))
        if k not in self.key:
            self.key[k] = len(self.V)
            self.V.append(p)
        return self.key[k]

    def tri(self, a, b, c, look, st=None):
        if len({a, b, c}) < 3:
            return
        P = np.array([self.V[a], self.V[b], self.V[c]])
        n = np.cross(P[1] - P[0], P[2] - P[0])
        if np.linalg.norm(n) < 1e-10:
            return
        st = [tuple(q) for q in st] if st is not None else [tuple(P[0][:2]), tuple(P[1][:2]), tuple(P[2][:2])]
        if n[2] < -0.2 * np.linalg.norm(n):
            a, b = b, a  # faces up
            st = [st[1], st[0], st[2]]
        self.F.append((a, b, c, look))
        self.ST.append(st)

    def quad(self, a, b, c, d, look, st=None):
        # split on the shorter diagonal (a crown or a curb face folds along its own line)
        P = [self.V[i] for i in (a, b, c, d)]
        pick = lambda *k: None if st is None else [st[i] for i in k]
        if np.linalg.norm(P[0] - P[2]) <= np.linalg.norm(P[1] - P[3]):
            self.tri(a, b, c, look, pick(0, 1, 2))
            self.tri(a, c, d, look, pick(0, 2, 3))
        else:
            self.tri(a, b, d, look, pick(0, 1, 3))
            self.tri(b, c, d, look, pick(1, 2, 3))

    def free_quad(self, P4, look, st=None):
        """A quad of its own vertices (paint, decals: overlays, never welded to the ground)."""
        k = len(self.V)
        for p in P4:
            self.V.append(np.asarray(p, float))
        self.quad(k, k + 1, k + 2, k + 3, look, st)

    def step(self, kind, **kw):
        self.log.append({"step": len(self.log), "kind": kind, **kw})

    def open_inside(self, probes=(0.005, 0.02, 0.04)):
        """Cracks and T-junctions in the ground (overlays left out): an edge with one face whose open side is covered
        a few millimetres to 4 cm out (the surface goes on past it, or resumes across a gap); an edge on the outline
        has nothing there. Edges with three or more faces count too (a fold). Vertical edges are skipped."""
        import shapely
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        cnt, third = {}, {}
        for a, b, c, lk in self.F:
            if is_overlay(lk):
                continue
            for e, o in (((a, b), c), ((b, c), a), ((c, a), b)):
                k = (min(e), max(e))
                cnt[k] = cnt.get(k, 0) + 1
                third[k] = o
        polys = [Polygon([self.V[a][:2], self.V[b][:2], self.V[c][:2]]) for a, b, c, lk in self.F if not is_overlay(lk)]
        foot = unary_union([p for p in polys if p.area > 1e-9])
        bad, probe_pts, owners = [], [], []
        for (a, b), n in cnt.items():
            if n > 2:
                bad.append((a, b))
                continue
            if n != 1:
                continue
            A, B = self.V[a][:2], self.V[b][:2]
            d = B - A
            if np.linalg.norm(d) < 1e-3:
                continue
            nrm = left(unit(d))
            if (self.V[third[(a, b)]][:2] - A) @ nrm > 0:
                nrm = -nrm
            m = (A + B) / 2
            for t in probes:
                probe_pts.append(m + t * nrm)
                owners.append((a, b))
        if probe_pts:
            P = np.array(probe_pts)
            hit = shapely.contains_xy(foot, P[:, 0], P[:, 1])
            bad += sorted({owners[i] for i in np.nonzero(hit)[0]})
        return bad


def blend(sec_a, sec_b, t):
    """Two sections with the same points, blended (a taper, a change of curb): offsets and heights; each span's
    look the nearer section's."""
    return [[a[0], a[1] * (1 - t) + b[1] * t, a[2] * (1 - t) + b[2] * t, a[3] if t < 0.5 else b[3]] for a, b in zip(sec_a, sec_b)]


# ---------------------------------------------------------------------------------------------------- paths
class Path2:
    """A 2D path with arclength: a polyline sampled finely; at(s), tangent(s); rows per level."""

    def __init__(self, xy, kind="polyline"):
        self.xy = np.asarray(xy, float)
        d = np.linalg.norm(np.diff(self.xy, axis=0), axis=1)
        self.s = np.r_[0, np.cumsum(d)]
        self.length = float(self.s[-1])
        self.kind = kind

    @classmethod
    def line(cls, p0, p1):
        return cls(np.array([p0, p1], float), "line")

    @classmethod
    def arc(cls, centre, r, a0, a1, n=None):
        n = n or max(8, int(abs(a1 - a0) * r / 0.05))
        a = np.linspace(a0, a1, n + 1)
        return cls(np.asarray(centre)[None] + r * np.c_[np.cos(a), np.sin(a)], "arc")

    @classmethod
    def spline(cls, ctrl, ds=0.05):
        """A Catmull-Rom spline through the control points."""
        C = np.asarray(ctrl, float)
        C = np.r_[C[:1] * 2 - C[1:2], C, C[-1:] * 2 - C[-2:-1]]
        out = []
        for i in range(1, len(C) - 2):
            p0, p1, p2, p3 = C[i - 1], C[i], C[i + 1], C[i + 2]
            n = max(2, int(np.linalg.norm(p2 - p1) / ds))
            for t in np.linspace(0, 1, n, endpoint=False):
                t2, t3 = t * t, t * t * t
                out.append(0.5 * ((2 * p1) + (-p0 + p2) * t + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 + (-p0 + 3 * p1 - 3 * p2 + p3) * t3))
        out.append(C[-2])
        return cls(np.array(out), "spline")

    def at(self, s):
        s = np.clip(np.atleast_1d(np.asarray(s, float)), 0, self.length)
        return np.c_[np.interp(s, self.s, self.xy[:, 0]), np.interp(s, self.s, self.xy[:, 1])]

    def tangent(self, s):
        s = np.atleast_1d(np.asarray(s, float))
        h = min(0.25, self.length / 4)
        return unit(self.at(np.clip(s + h, 0, self.length)) - self.at(np.clip(s - h, 0, self.length)))

    def stations(self, level, extra=()):
        """Rows: the ends; low: one per ARC_DEG of turn; medium/high: STEP apart."""
        st = STEP[level]
        if st is None:
            ss = [0.0]
            t0 = self.tangent(0.0)[0]
            for s in np.arange(0.05, self.length, 0.05):
                t = self.tangent(s)[0]
                if np.degrees(np.arccos(np.clip(t @ t0, -1, 1))) >= ARC_DEG:
                    ss.append(float(s))
                    t0 = t
            ss.append(self.length)
        else:
            ss = list(np.linspace(0, self.length, max(1, int(np.ceil(self.length / st))) + 1))
        return np.array(sorted(set(np.round(np.r_[ss, list(extra)], 6))))


# ---------------------------------------------------------------------------------------------------- strips
def extrude(path, section_at, level, z_base, name="segment", z_row=None, stations=None, s0=0.0):
    """A strip: the cross-section section_at(s) (the same points all along) at each row of the path, offsets across
    its left normal, heights z_row(xy, section) or z_base(xy) + the profile's. Not in the pool yet: a strip can be
    joined (its ends moved) first. stations: the rows' arclengths in place of the path's own."""
    S = np.array(sorted(set(np.round(stations, 6)))) if stations is not None else path.stations(level)
    names, looks, offs, xyz = None, None, [], []
    for s in S:
        sec = section_at(s)
        names = [p[0] for p in sec]
        looks = [p[3] for p in sec]
        p = path.at(s)[0]
        n = left(path.tangent(s)[0])
        xy = p[None] + np.array([q[1] for q in sec])[:, None] * n[None]
        z = z_row(xy, sec) if z_row is not None else z_base(xy) + np.array([q[2] for q in sec])
        offs.append(np.array([q[1] for q in sec]))
        xyz.append(np.c_[xy, z])
    return {"name": name, "path": path, "s": S, "s0": s0, "names": names, "looks": looks, "offs": offs, "xyz": xyz, "ids": None, "moved": [0.0, 0.0]}


def extrude_along(host_xyz, section_at, level, name="along", side=1, edge_col=0, level_z=None, rise_run=1.2, weld_xy=0.0):
    """A strip laid along another network's edge (a sidewalk on a curb's back): its path is that edge's own points,
    a row at each (so its edge column is those vertices: emit(..., share=(edge_col, host ids[kept]))), the section's
    offsets measured from the edge toward `side` (+1 the path's left, -1 its right), heights the edge's plus the
    section's own over its edge point. Repeated host points are dropped (strip["kept"]: the host indices used).
    level_z(xy) -> the strip's own level there (a sidewalk's at its curb's full height): where the host edge has been
    lowered (a curb ramp), the strip climbs back from it to its own level over rise_run (ADA 1:12 for a 10 cm curb
    over 1.2 m), a smoothstep across, so the walk dips into the ramp and its flares and is level elsewhere. weld_xy: a
    far point that close to the last row's is that point (the caller's plan tolerance)."""
    H = np.asarray(host_xyz, float)
    keep = [0] + [i for i in range(1, len(H)) if np.linalg.norm(H[i, :2] - H[i - 1, :2]) > 1e-4]
    H = H[keep]
    path = Path2(H[:, :2])
    # a closed edge (a block's curb backs all the way round): the first and last rows are one row, their normal
    # across the joint, so the strip closes on itself (the pool welds the two rows by position)
    closed = len(H) > 3 and np.linalg.norm(H[0, :2] - H[-1, :2]) < 1e-4
    names, looks, offs, xyz, curves, seen_xy = None, None, [], [], {}, {}
    for i, s in enumerate(path.s):
        sec = section_at(s)
        names = [q[0] for q in sec]
        looks = [q[3] for q in sec]
        o = np.array([q[1] for q in sec])
        rel = np.array([q[2] for q in sec]) - sec[edge_col][2]
        a = H[i - 1, :2] if i > 0 else (H[-2, :2] if closed else H[0, :2])
        b = H[i + 1, :2] if i < len(H) - 1 else (H[1, :2] if closed else H[-1, :2])
        nrm = left(unit(b - a)) * side  # across the mean of the vertex's two edges
        d = np.abs(o - o[edge_col])
        w = float(d.max())
        far = H[i, :2] + w * nrm
        if w > 1e-6:
            # the far edge on the host's own offset curve: past a bend's centre the rows fan to its corner instead of
            # crossing (a walk round a corner's curb ends at the building's corner)
            key = round(w * side, 2)
            if key not in curves:
                from shapely.geometry import LineString

                oc = LineString(H[:, :2]).offset_curve(w * side, join_style="mitre", mitre_limit=10.0)
                curves[key] = oc
            from shapely.geometry import Point
            from shapely.ops import nearest_points

            far = np.array(nearest_points(curves[key], Point(*far))[0].coords[0])
        if xyz and w > 1e-6:
            # a width that changes where rows converge (inside a bend) can send this row's far point behind the last
            # one's: the quad between them would fold over, so the row fans to the last far point instead
            Hp, Fp = H[i - 1, :2], xyz[-1][int(np.argmax(np.abs(offs[-1] - offs[-1][edge_col])))][:2]
            cr = lambda p, q, r: (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
            # (and one within weld_xy of it is that point: fans at slightly different widths meet in one corner)
            if side * cr(Hp, H[i, :2], far) <= 0 or side * cr(Hp, far, Fp) < 0 or np.linalg.norm(far - Fp) < weld_xy:
                far = Fp.copy()
        xy = H[i, :2][None] + (d / max(w, 1e-9))[:, None] * (far - H[i, :2])[None]
        z = H[i, 2] + rel
        if level_z is not None:
            own = level_z(xy) + rel  # the strip at its own level
            dip = own - z  # how far the host edge was lowered here (0 off a ramp)
            x = np.clip(d / rise_run, 0, 1)
            z = z + dip * (x * x * (3 - 2 * x))
        # rows fanning to one corner meet in one point: one height there (else a sliver folds between them)
        for q in range(len(xy)):
            k_ = (round(float(xy[q, 0]), 3), round(float(xy[q, 1]), 3))
            if k_ in seen_xy:
                z[q] = seen_xy[k_]
            else:
                seen_xy[k_] = z[q]
        xyz.append(np.c_[xy, z])
        offs.append(o)
    if closed and len(xyz[0]) == len(xyz[-1]):
        xyz[-1], offs[-1] = xyz[0].copy(), offs[0].copy()
    return {"name": name, "path": path, "s": path.s.copy(), "s0": 0.0, "names": names, "looks": looks, "offs": offs, "xyz": xyz,
            "ids": None, "moved": [0.0, 0.0], "kept": keep}


def snap_edge(strip, col, host_xyz, t=1.0):
    """A strip placed beside another network's edge (from data, a little off) moved onto it: each row's `col` point
    onto the host's point at that row, the row's other points by a smoothstep falloff across the strip over 20x the
    move (JOIN_SLOPE), never past the strip's far edge; the rows were laid at the host's points (extrude_along), so
    the edge then welds (emit with share). Returns the largest move."""
    H = np.asarray(host_xyz, float)[strip.get("kept", slice(None))]
    worst = 0.0
    for i in range(len(strip["xyz"])):
        P = strip["xyz"][i]
        D = (H[i] - P[col]) * t
        worst = max(worst, float(np.abs(H[i] - P[col]).max()))
        d = np.linalg.norm(P[:, :2] - P[col, :2], axis=1)
        L = min(max(JOIN_SLOPE * float(np.abs(D).max()), 1e-6), max(d.max(), 1e-6))
        x = np.clip(1 - d / L, 0, 1)
        strip["xyz"][i] = P + (x * x * (3 - 2 * x))[:, None] * D[None]
    return worst


def _blend_end(strip, end, target, length, t_all=1.0):
    """Move a strip's rows near one end toward the target row: the end row onto it, the rows within `length` by a
    smoothstep falloff (each point by its own displacement), the rest untouched."""
    S = strip["s"]
    i_end = 0 if end == "start" else len(S) - 1
    D = (np.asarray(target, float) - strip["xyz"][i_end]) * t_all
    dist = (S - S[0]) if end == "start" else (S[-1] - S)
    for i in range(len(S)):
        t = 1.0 - dist[i] / max(length, 1e-9)
        if t <= 0:
            continue
        w = t * t * (3 - 2 * t)
        strip["xyz"][i] = strip["xyz"][i] + w * D
    strip["moved"][0 if end == "start" else 1] = float(np.abs(D).max())


def mismatch(a_row, b_row, tangent):
    """How two end rows miss each other: (largest gap and largest overlap along the street, in m; largest step
    across it in plan; largest height step)."""
    d = b_row - a_row
    along = d[:, :2] @ tangent
    across = np.abs(d[:, :2] @ left(tangent))
    return {"gap_m": round(float(max(along.max(), 0.0)), 3), "overlap_m": round(float(max(-along.min(), 0.0)), 3),
            "across_m": round(float(across.max()), 3), "height_m": round(float(np.abs(d[:, 2]).max()), 3)}


def join(a, b, name="join", t=1.0, ends=("end", "start")):
    """Join strip a's end to strip b's (placed from data: a little off in place, angle, height or width; ends: which
    end of each, default a's last row to b's first): both end rows move onto their average row (point by point),
    each blended back into its own body over JOIN_SLOPE times the largest move (so the bend stays under 1 in 20), at
    most a third of its length and at least to its neighbouring row. The bodies stay where they were placed. Then
    emit b with first (or last) = a's ids there. t < 1 moves the ends that fraction of the way (an animation)."""
    ia = -1 if ends[0] == "end" else 0
    ib = -1 if ends[1] == "end" else 0
    A, B = a["xyz"][ia], b["xyz"][ib]
    if len(A) != len(B):
        raise ValueError(f"{name}: rows of {len(A)} and {len(B)} points do not join")
    tan = a["path"].tangent(a["path"].length if ia == -1 else 0.0)[0]
    before = mismatch(A, B, tan)
    M = (A + B) / 2
    mv = float(np.abs(M - A).max())
    for st, end in ((a, ends[0]), (b, ends[1])):
        S = st["s"]
        L = min(max(JOIN_SLOPE * mv, (S[1] - S[0]) if end == "start" else (S[-1] - S[-2])), (S[-1] - S[0]) / 3)
        _blend_end(st, end, M, L, t)
    return {"before": before, "after": mismatch(a["xyz"][ia], b["xyz"][ib], tan)}


def snap(strip, end, mouth_xyz, t=1.0):
    """A strip's end onto a fixed row (a junction's mouth: the strip's own order), blended back like join()."""
    i = 0 if end == "start" else -1
    T = np.asarray(mouth_xyz, float)
    mv = float(np.abs(T - strip["xyz"][i]).max())
    S = strip["s"]
    L = min(max(JOIN_SLOPE * mv, (S[1] - S[0]) if end == "start" else (S[-1] - S[-2])), (S[-1] - S[0]) / 3)
    _blend_end(strip, end, T, L, t)
    return mv


def emit(pool, strip, first=None, last=None, share=None):
    """The strip's rows into the pool, faces between consecutive rows, each span its look, st (s0 + arclength,
    offset) in metres. first / last: the vertex ids the first / last row takes (the row it joined: shared). share:
    (column, ids per row): a column of every row is another network's vertices (a sidewalk along a curb's back)."""
    rows = []
    n = len(strip["s"])
    for i in range(n):
        if i == 0 and first is not None:
            ids = list(first)
            pool.step("join", piece=strip["name"], at="start", ids=ids)
        elif i == n - 1 and last is not None:
            ids = list(last)
            pool.step("join", piece=strip["name"], at="end", ids=ids)
        else:
            ids = [pool.v(p) for p in strip["xyz"][i]]
        if share is not None:
            ids[share[0]] = share[1][i]
        if len(ids) != len(strip["xyz"][i]):
            raise ValueError(f"{strip['name']}: row {i} has {len(strip['xyz'][i])} points, the edge it joins {len(ids)}")
        rows.append(ids)
        strip["xyz"][i] = np.array([pool.V[j] for j in ids])
        pool.step("extrude", piece=strip["name"], row=i, s=round(float(strip["s"][i]), 3), ids=ids, xyz=np.round(strip["xyz"][i], 3).tolist())
    for i in range(n - 1):
        sta = [(strip["s0"] + strip["s"][i], o) for o in strip["offs"][i]]
        stb = [(strip["s0"] + strip["s"][i + 1], o) for o in strip["offs"][i + 1]]
        connect(pool, rows[i], rows[i + 1], strip["looks"], strip["looks"], strip["names"], strip["names"], sta, stb)
    strip["ids"] = rows
    strip["rows"] = rows
    return strip


def sweep(pool, path, section_at, level, z_base, first=None, last=None, name="segment", z_row=None, stations=None, s0=0.0):
    """extrude + emit in one go (a piece with nothing to join but given rows)."""
    st = extrude(path, section_at, level, z_base, name, z_row, stations, s0)
    return emit(pool, st, first, last)


def connect(pool, A, B, looks_a, looks_b, names_a, names_b, st_a=None, st_b=None):
    """Faces between two consecutive rows. Rows with the same names: a quad per span. Rows whose outer bands differ in
    count (the two sides of a junction's corner): the common points as quads, then each row's outer band (past the last
    common point) joined by a zipper (both polylines walked by their fraction of length), so both rows keep all
    their vertices."""
    if names_a == names_b:
        for j in range(len(A) - 1):
            if looks_a[j]:
                pool.quad(A[j], A[j + 1], B[j + 1], B[j], looks_a[j], None if st_a is None else [st_a[j], st_a[j + 1], st_b[j + 1], st_b[j]])
        return
    common = 0
    while common < min(len(names_a), len(names_b)) and names_a[common] == names_b[common]:
        common += 1
    for j in range(common - 1):
        if looks_a[j]:
            pool.quad(A[j], A[j + 1], B[j + 1], B[j], looks_a[j])
    ia, ib = A[common - 1:], B[common - 1:]
    if len(ia) < 2 or len(ib) < 2:
        return
    look = looks_a[common - 1] or looks_b[common - 1] or "slab"
    PA = np.array([pool.V[q] for q in ia])
    PB = np.array([pool.V[q] for q in ib])
    fa = np.r_[0, np.cumsum(np.linalg.norm(np.diff(PA[:, :2], axis=0), axis=1))]
    fb = np.r_[0, np.cumsum(np.linalg.norm(np.diff(PB[:, :2], axis=0), axis=1))]
    fa, fb = fa / max(fa[-1], 1e-9), fb / max(fb[-1], 1e-9)
    i = j = 0
    while i < len(ia) - 1 or j < len(ib) - 1:
        if j >= len(ib) - 1 or (i < len(ia) - 1 and fa[i + 1] <= fb[j + 1]):
            pool.tri(ia[i], ia[i + 1], ib[j], look)
            i += 1
        else:
            pool.tri(ia[i], ib[j + 1], ib[j], look)
            j += 1


def _at(strip, s, o):
    """A point on a strip (emitted or not) at arclength s and offset o: between its rows' points by offset, between
    rows by s, so paint follows every move join() made."""
    S = strip["s"]
    i = int(np.clip(np.searchsorted(S, s) - 1, 0, len(S) - 2))
    t = (s - S[i]) / max(S[i + 1] - S[i], 1e-9)
    pa = np.array([np.interp(o, strip["offs"][i], strip["xyz"][i][:, k]) for k in range(3)])
    pb = np.array([np.interp(o, strip["offs"][i + 1], strip["xyz"][i + 1][:, k]) for k in range(3)])
    return pa * (1 - t) + pb * t


def along(pool, strip, offset_at, width, look, s_lo=None, s_hi=None, up=DECAL_UP, width_at=None):
    """A band riding a strip (paint, a tyre track, a kerb line): from s_lo to s_hi at offset_at(s) (a number or a
    function of s), `width` wide (or width_at(s)), `up` over the strip's own points (so it follows every join), a
    quad per strip row, st (s, offset). Returns the quads made."""
    S = strip["s"]
    s_lo = S[0] if s_lo is None else s_lo
    s_hi = S[-1] if s_hi is None else s_hi
    off = offset_at if callable(offset_at) else (lambda s: offset_at)
    wid = width_at or (lambda s: width)
    ss = np.r_[s_lo, S[(S > s_lo) & (S < s_hi)], s_hi]
    n = 0
    for s1, s2 in zip(ss[:-1], ss[1:]):
        o1, o2, w1, w2 = off(s1), off(s2), wid(s1), wid(s2)
        P = [_at(strip, s1, o1 - w1 / 2), _at(strip, s1, o1 + w1 / 2), _at(strip, s2, o2 + w2 / 2), _at(strip, s2, o2 - w2 / 2)]
        for p in P:
            p[2] += up
        pool.free_quad(P, look, [(s1, o1 - w1 / 2), (s1, o1 + w1 / 2), (s2, o2 + w2 / 2), (s2, o2 - w2 / 2)])
        n += 1
    return n


# ---------------------------------------------------------------------------------------------------- junctions
class Arm:
    """A street leaving a junction: its unit direction (out of the junction), its profile as seen from the junction
    (its right side on the right looking out), the corner radius on its left (a number, or R(C, ua, ub, theta) ->
    radius fitted to the corner's own data), its axis origin (default the junction's centre; stations along it from
    there), the profile's point counts (its street's, so its rows weld)."""

    def __init__(self, u, profile, R=4.57, name=None, origin=None, counts=None):
        self.u = unit(np.asarray(u, float))
        self.profile = profile
        self.R = R
        self.name = name
        self.o = None if origin is None else np.asarray(origin, float)
        self.counts = counts


def junction(pool, centre, arms, level, z_base, name="junction", z_row=None):
    """A node made from its arms' cross-sections and whatever each arm's sides have (a road's junction, a sidewalk's
    plaza). Between neighbouring arms (counter-clockwise), a's left side and b's right side: their lines at the half
    width meet at C; when both edges are hard (a curb), the side profile is swept as one corner from a's mouth along
    that line, round a fillet of radius R, and out along b's to its mouth (up to carry_end always; the outer band, a
    sidewalk, only when both have one, fanning out past the fillet's centre to where the two outer edges meet;
    differing point counts joined by the zipper at the end); when either is open, the core's edge alone turns the
    fillet. Two arms straight across from each other (a T's through side) are joined by a straight run of
    their common side. Each arm's mouth is the farthest of its corners' tangent points (and building corners). The
    road patch is bounded by the mouths' road points and the corners' road ends, every one a vertex of those rows.
    Returns {"mouths": [{"ids", "xyz", "s", "names", "counts"} per arm in the given order], "ring": ids}."""
    c0 = np.asarray(centre, float)
    for a in arms:
        if a.o is None:
            a.o = c0
    order = sorted(range(len(arms)), key=lambda k: np.arctan2(arms[k].u[1], arms[k].u[0]))
    A = [arms[k] for k in order]
    nA = len(A)
    counts = [a.counts or a.profile.counts(level) for a in A]
    pool.step("junction", piece=name, centre=c0.round(3).tolist(),
              arms=[{"dir": a.u.round(4).tolist(), "origin": a.o.round(3).tolist(), "half": list(a.profile.half),
                     "sides": [a.profile.describe(k) for k in (0, 1)]} for a in A])

    def line_of(a, k):
        n = left(a.u)
        sign = 1 if k == 1 else -1
        return a.o + sign * a.profile.half[k] * n, a.u, sign * n

    corners = []
    for i in range(nA):
        a, b = A[i], A[(i + 1) % nA]
        gap = (np.degrees(np.arctan2(b.u[1], b.u[0]) - np.arctan2(a.u[1], a.u[0]))) % 360 if nA > 1 else 360
        curbed = a.profile.edge_kind(1) == "hard" and b.profile.edge_kind(0) == "hard"
        walk = curbed and a.profile.outer(1)[1] > 0 and b.profile.outer(0)[1] > 0
        if 179.0 <= gap <= 181.0:
            corners.append({"kind": "straight", "a": i, "b": (i + 1) % nA, "curbed": curbed, "walk": walk})
            continue
        pa, ua, na = line_of(a, 1)
        pb, ub, nb = line_of(b, 0)
        C = line_x(pa, ua, pb, ub)[0]
        theta = float(np.arccos(np.clip(ua @ ub, -1, 1)))
        R = float(a.R(C, ua, ub, theta)) if callable(a.R) else float(a.R)
        tt = R / np.tan(theta / 2)
        TA, TB = C + tt * ua, C + tt * ub
        c = {"kind": "fillet", "a": i, "b": (i + 1) % nA, "C": C, "R": R, "theta": theta, "TA": TA, "TB": TB, "reflex": gap > 181.0,
             "sA": float((TA - a.o) @ ua), "sB": float((TB - b.o) @ ub), "curbed": curbed, "walk": walk, "na": na, "nb": nb}
        if walk and not c["reflex"]:
            Xe = line_x(pa + na * sum(a.profile.outer(1)), ua, pb + nb * sum(b.profile.outer(0)), ub)
            if Xe is not None:
                c.update(Xe=Xe[0], sXA=float((Xe[0] - a.o) @ ua), sXB=float((Xe[0] - b.o) @ ub))
        corners.append(c)
    mouth = []
    for i, a in enumerate(A):
        ss = [max(c["sA"], c.get("sXA", -1e9)) for c in corners if c["kind"] == "fillet" and c["a"] == i] + \
             [max(c["sB"], c.get("sXB", -1e9)) for c in corners if c["kind"] == "fillet" and c["b"] == i]
        mouth.append(max(ss) if ss else max(arm.profile.half[0] + arm.profile.half[1] for arm in A) / 2)
    mouths = []
    for i, a in enumerate(A):
        sec = a.profile.section(level, counts[i])
        p = a.o + mouth[i] * a.u
        xy = p[None] + np.array([q[1] for q in sec])[:, None] * left(a.u)[None]
        z = z_row(xy, sec) if z_row is not None else z_base(xy) + np.array([q[2] for q in sec])
        ids = [pool.v([*q, zz]) for q, zz in zip(xy, z)]
        mouths.append({"ids": ids, "xyz": np.array([pool.V[k] for k in ids]), "s": float(mouth[i]), "names": [q[0] for q in sec],
                       "counts": counts[i], "arm": order[i], "u": a.u, "origin": a.o})
        pool.step("mouth", piece=name, arm=int(order[i]), s=round(float(mouth[i]), 3), ids=ids, xyz=np.round(np.c_[xy, z], 3).tolist())

    def side_of(i, k):
        m = mouths[i]
        nm = m["names"]
        pre = "L_" if k == 1 else "R_"
        j0 = nm.index(pre + A[i].profile.core_end(k))
        if k == 1:
            return m["ids"][j0:], [q[2:] for q in nm[j0:]]
        return m["ids"][: j0 + 1][::-1], [q[2:] for q in nm[: j0 + 1][::-1]]

    def keep(names, walk, end):
        if walk or end not in names:
            return len(names)
        return names.index(end) + 1

    for c in corners:
        i, j = c["a"], c["b"]
        ea, na_ = side_of(i, 1)
        eb, nb_ = side_of(j, 0)
        if not c["curbed"]:
            ea, na_, eb, nb_ = ea[:1], na_[:1], eb[:1], nb_[:1]
        else:
            ka, kb = keep(na_, c["walk"], A[i].profile.carry_end(1)), keep(nb_, c["walk"], A[j].profile.carry_end(0))
            ea, na_, eb, nb_ = ea[:ka], na_[:ka], eb[:kb], nb_[:kb]
        Pa = np.array([pool.V[q] for q in ea])
        Pb = np.array([pool.V[q] for q in eb])
        relA = Pa[:, 2] - z_base(Pa[:, :2])
        relB = Pb[:, 2] - z_base(Pb[:, :2])
        side_a = A[i].profile.side_section(level, 1, counts[i])[: len(ea)]
        looks_a = [q[3] for q in side_a][:-1] + [None]
        looks_b = [q[3] for q in A[j].profile.side_section(level, 0, counts[j])[: len(eb)]][:-1] + [None]
        st = STEP[level]
        if c["kind"] == "straight":
            L = np.linalg.norm(Pa[0, :2] - Pb[0, :2])
            T = np.linspace(0, 1, 2 if st is None else max(2, int(np.ceil(L / st)) + 1))
            rows = [ea]
            same = len(Pa) == len(Pb)
            for t in T[1:-1]:
                xy = Pa[:, :2] * (1 - t) + Pb[:, :2] * t if same else Pa[:, :2] + (Pb[0, :2] - Pa[0, :2]) * t
                rel = relA * (1 - t) + relB * t if same else relA
                rows.append([pool.v([*q, zz]) for q, zz in zip(xy, z_base(xy) + rel)])
            rows.append(eb)
            for r in range(len(rows) - 1):
                last_ = r == len(rows) - 2
                connect(pool, rows[r], rows[r + 1], looks_a, looks_b if last_ else looks_a, na_, nb_ if last_ else na_)
            c["rim"] = [r[0] for r in rows]
            c["rows"], c["names_a"], c["names_b"] = rows, na_, nb_
            pool.step("curb_across" if c["curbed"] else "edge_across", piece=name, arms=[int(order[i]), int(order[j])], rows=len(rows))
            continue
        ua, ub = A[i].u, A[j].u
        na, nb = c["na"], c["nb"]
        C, R = c["C"], c["R"]
        O = C + R / np.sin(c["theta"] / 2) * unit(ua + ub)
        a0 = np.arctan2(*(c["TA"] - O)[::-1])
        a1 = np.arctan2(*(c["TB"] - O)[::-1])
        sw = (a1 - a0 + np.pi) % (2 * np.pi) - np.pi
        footA = A[i].o + mouth[i] * ua + na * A[i].profile.half[1]
        footB = A[j].o + mouth[j] * ub + nb * A[j].profile.half[0]
        LA = float((footA - c["TA"]) @ ua)
        LB = float((footB - c["TB"]) @ ub)
        n_a = 1 if st is None or LA < 1e-6 else int(np.ceil(LA / st))
        n_b = 1 if st is None or LB < 1e-6 else int(np.ceil(LB / st))
        n_arc = max(2, int(np.ceil(abs(np.degrees(sw)) / ARC_DEG))) if st is None else max(2, int(np.ceil(abs(sw) * (R + 0.3) / st)))
        feet = [(footA, na, "a")]
        for k in range(1, n_a + 1):
            feet.append((footA + (c["TA"] - footA) * k / n_a, na, "a"))
        for k in range(1, n_arc):
            ang = a0 + sw * k / n_arc
            r = np.array([np.cos(ang), np.sin(ang)])
            feet.append((O + R * r, (-r if not c["reflex"] else r), "arc"))
        for k in range(0, n_b + 1):
            feet.append((c["TB"] + (footB - c["TB"]) * k / n_b, nb, "b"))
        dedup = [feet[0]]
        for f in feet[1:]:
            if np.linalg.norm(f[0] - dedup[-1][0]) > 1e-4:
                dedup.append(f)
        feet = dedup
        offs = np.array([q[1] for q in side_a])
        Xe = c.get("Xe")
        o_e = offs[-1]

        def edge_q(f, nout, u):
            q = f + o_e * nout
            if Xe is not None and (q - Xe) @ u < 0:
                return Xe
            return q
        QA, QB = edge_q(c["TA"], na, ua), edge_q(c["TB"], nb, ub)
        o_t = R - 0.3 if not c["reflex"] else np.inf
        Fs = np.r_[0, np.cumsum([np.linalg.norm(feet[k + 1][0] - feet[k][0]) for k in range(len(feet) - 1)])]
        rows = []
        for k, (f, nout, part) in enumerate(feet):
            if k == 0:
                rows.append(list(ea))
                continue
            if k == len(feet) - 1:
                rows.append(list(eb))
                continue
            frac = Fs[k] / max(Fs[-1], 1e-9)
            Q = edge_q(f, nout, ua) if part == "a" else edge_q(f, nout, ub) if part == "b" else (Xe if Xe is not None else QA + (QB - QA) * frac)
            o_lim = min(o_t, o_e)
            Pt = f + o_lim * nout
            xy = np.array([f + o * nout if (o <= o_lim or not c["walk"]) else Pt + (Q - Pt) * (o - o_lim) / max(o_e - o_lim, 1e-9) for o in offs])
            rel = relA * (1 - frac) + (relB[: len(relA)] if len(relB) >= len(relA) else np.r_[relB, np.repeat(relB[-1:], len(relA) - len(relB))]) * frac
            rows.append([pool.v([*q, zz]) for q, zz in zip(xy, z_base(xy) + rel)])
        for r in range(len(rows) - 1):
            last_ = r == len(rows) - 2
            if last_ and nb_ != na_:
                connect(pool, rows[r], rows[r + 1], looks_a, looks_b, na_, nb_)
            else:
                connect(pool, rows[r], rows[r + 1], looks_a, looks_a, na_, na_, [(Fs[r], o) for o in offs], [(Fs[r + 1], o) for o in offs])
        c["rim"] = [r[0] for r in rows]
        c["rows"], c["names_a"], c["names_b"] = rows, na_, nb_
        pool.step("corner", piece=name, arms=[int(order[i]), int(order[j])], radius=round(float(R), 3), rows=len(rows),
                  carries="curb and sidewalk" if c["walk"] else ("curb" if c["curbed"] else "the road's edge"))
    ring = []
    for i in range(nA):
        m = mouths[i]
        nm = m["names"]
        jr = nm.index("R_" + A[i].profile.core_end(0))
        jl = nm.index("L_" + A[i].profile.core_end(1))
        ring += m["ids"][jr: jl + 1]
        ring += corners[i]["rim"][1:-1]
    ring = [q for k, q in enumerate(ring) if q != ring[k - 1]]
    patch(pool, ring, level, z_base, name, A[0].profile.core_look)
    corner_out = [{"arms": [int(order[c["a"]]), int(order[c["b"]])], "kind": c["kind"], "curbed": c["curbed"], "rows": c["rows"],
                   "names": c["names_a"], "names_b": c["names_b"]} for c in corners]
    return {"mouths": [mouths[[m["arm"] for m in mouths].index(k)] for k in range(len(arms))], "ring": ring, "corners": corner_out}


def patch(pool, ring, level, z_base, name="patch", look="asphalt"):
    """Triangulate a road patch bounded by the ring (vertex ids in order): the rim's own vertices, plus (medium/high)
    interior points STEP apart wherever none falls in a rim edge's diametral circle, so Delaunay keeps every rim
    edge; when the result is not watertight (every rim edge once, every other edge twice), the rim's constrained
    triangulation with each interior point splitting the triangle it lies in. Interior heights: z_base plus the
    rim's offset over z_base carried in by inverse distance."""
    from scipy.spatial import Delaunay
    import shapely
    from shapely.geometry import Point, Polygon

    P = np.array([pool.V[i] for i in ring])
    poly = Polygon(P[:, :2])
    if not poly.is_valid:
        poly = poly.buffer(0)
    st = STEP[level]
    inner = np.zeros((0, 2))
    if st:
        x0, y0, x1, y1 = poly.bounds
        gx, gy = np.meshgrid(np.arange(x0 + st / 2, x1, st), np.arange(y0 + st / 2, y1, st))
        cand = np.c_[gx.ravel(), gy.ravel()]
        if len(cand):
            cand = cand[shapely.contains_xy(poly, cand[:, 0], cand[:, 1])]
        Am, Bm = P[:, :2], np.roll(P[:, :2], -1, 0)
        Cm, rr = (Am + Bm) / 2, np.linalg.norm(Bm - Am, axis=1) / 2
        keep = np.ones(len(cand), bool)
        for cc, r in zip(Cm, rr):
            keep &= np.linalg.norm(cand - cc, axis=1) > r + 0.05
        inner = cand[keep]
    ids = list(ring)
    if len(inner):
        rel = P[:, 2] - z_base(P[:, :2])
        d = np.linalg.norm(inner[:, None] - P[None, :, :2], axis=2)
        w = 1 / np.maximum(d, 1e-3) ** 2
        z = z_base(inner) + (w * rel[None]).sum(1) / w.sum(1)
        ids += [pool.v([*q, zz]) for q, zz in zip(inner, z)]
    allp = np.array([pool.V[i][:2] for i in ids])
    rim = {(min(ring[k], ring[(k + 1) % len(ring)]), max(ring[k], ring[(k + 1) % len(ring)])) for k in range(len(ring))}

    def valid(tris):
        cnt = {}
        for t in tris:
            A_, B_, C_ = (pool.V[k][:2] for k in t)
            if abs((B_[0] - A_[0]) * (C_[1] - A_[1]) - (C_[0] - A_[0]) * (B_[1] - A_[1])) < 1e-8:
                return False
            for e in ((t[0], t[1]), (t[1], t[2]), (t[2], t[0])):
                k = (min(e), max(e))
                cnt[k] = cnt.get(k, 0) + 1
        return all((n == 1) == (e in rim) and n <= 2 for e, n in cnt.items()) and rim <= set(cnt)

    tris, ok = [], False
    if len(allp) >= 3:
        try:
            D = Delaunay(allp)
            tris = [tuple(ids[k] for k in t) for t in D.simplices if poly.contains(Point(*allp[t].mean(0)))]
            ok = valid(tris)
        except Exception:
            ok = False
    if not ok:
        from scipy.spatial import cKDTree

        tris = []
        kd = cKDTree(P[:, :2])
        for t in shapely.constrained_delaunay_triangles(poly).geoms:
            _, jj = kd.query(np.array(t.exterior.coords)[:3])
            tris.append(tuple(ring[k] for k in jj))
        for vid in ids[len(ring):]:
            p = pool.V[vid][:2]
            for ti, t in enumerate(tris):
                A_, B_, C_ = (pool.V[k][:2] for k in t)
                den = (B_[1] - C_[1]) * (A_[0] - C_[0]) + (C_[0] - B_[0]) * (A_[1] - C_[1])
                if abs(den) < 1e-12:
                    continue
                l1 = ((B_[1] - C_[1]) * (p[0] - C_[0]) + (C_[0] - B_[0]) * (p[1] - C_[1])) / den
                l2 = ((C_[1] - A_[1]) * (p[0] - C_[0]) + (A_[0] - C_[0]) * (p[1] - C_[1])) / den
                if min(l1, l2, 1 - l1 - l2) > 1e-3:
                    tris[ti: ti + 1] = [(t[0], t[1], vid), (t[1], t[2], vid), (t[2], t[0], vid)]
                    break
    for a, b, c in tris:
        pool.tri(a, b, c, look)
    pool.step("patch", piece=name, rim=list(map(int, ring)), interior=int(len(ids) - len(ring)), triangles=len(tris), delaunay=bool(ok))


def end_cap(pool, strip, profile, level, z_base, name="end_cap"):
    """A dead end: an emitted strip's last row closed by its sides swept round a half circle from the left side to
    the right (a cul-de-sac bulb: the road's end at the road's half width from the axis's end, the sides outside it;
    sides that differ meet with the zipper half way), and the road patch inside it."""
    path, last, names = strip["path"], strip["ids"][-1], strip["names"]
    end = path.at(path.length)[0]
    u = path.tangent(path.length)[0]
    n = left(u)
    jl = names.index("L_" + profile.core_end(1))
    jr = names.index("R_" + profile.core_end(0))
    L_ids, R_ids = last[jl:], last[: jr + 1][::-1]
    Ln, Rn = [q[2:] for q in names[jl:]], [q[2:] for q in names[: jr + 1][::-1]]
    PL = np.array([pool.V[q] for q in L_ids])
    PR = np.array([pool.V[q] for q in R_ids])
    looks_l = [q[3] for q in profile.side_section(level, 1)]
    looks_r = [q[3] for q in profile.side_section(level, 0)]
    rL = (PL[:, :2] - end) @ n
    rR = -((PR[:, :2] - end) @ n)
    st = STEP[level]
    half = (profile.half[0] + profile.half[1]) / 2
    k = max(4, int(np.ceil(180 / ARC_DEG))) if st is None else max(4, int(np.ceil(np.pi * half / st)))
    same = len(rL) == len(rR)
    rows, rnames = [L_ids], [Ln]
    for phi in np.linspace(0, 1, k + 1)[1:-1]:
        ang = np.pi * phi
        d = n * np.cos(ang) + u * np.sin(ang)
        if same:
            rr = rL * (1 - phi) + rR * phi
            rel = (PL[:, 2] - z_base(PL[:, :2])) * (1 - phi) + (PR[:, 2] - z_base(PR[:, :2])) * phi
        else:
            P_, r_ = (PL, rL) if phi < 0.5 else (PR, rR)
            rr, rel = r_, P_[:, 2] - z_base(P_[:, :2])
        xy = end[None] + rr[:, None] * d[None]
        rows.append([pool.v([*q, zz]) for q, zz in zip(xy, z_base(xy) + rel)])
        rnames.append(Ln if (same or phi < 0.5) else Rn)
    rows.append(R_ids)
    rnames.append(Rn)
    for r in range(len(rows) - 1):
        la = looks_l if rnames[r] == Ln else looks_r
        lb = looks_l if rnames[r + 1] == Ln else looks_r
        connect(pool, rows[r], rows[r + 1], la, lb, rnames[r], rnames[r + 1])
    pool.step("end_cap", piece=name, rows=len(rows))
    ring = list(reversed(last[jr: jl + 1])) + [rows[i][0] for i in range(len(rows) - 2, 0, -1)]
    patch(pool, ring, level, z_base, name, profile.core_look)
    return {"rows": rows}
