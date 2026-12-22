"""The road builder's core, the way road-builder games build streets: a carriageway (its lanes and their paint) with
optional, independent attachments on each side (parking, bike lane, shoulder, gutter, curb of a type), all on the
carriageway's side of the curb (a sidewalk is its own network, sidewalk_kit.py, joined to the curb's back),
extruded along a path; junctions made from whatever their arms have; pieces placed from data joined end to
end by deforming only their ends onto a shared mouth; everything in one welded vertex pool. street_builder.py builds
the scene's streets with these functions; street_templates.py builds the template pieces and the merge / join /
adapt demos with the same ones.

    side = Side(parking=2.4, curb=("gutter", 0.15))
    prof = Profile(lanes=((3.3,), (3.3,)), sides=(side, side))
    a = extrude(Path2.line(p0, p1), lambda s: prof.section(level), level, z_base)     # a strip: rows of points
    b = extrude(Path2.line(p1b, p2), ...)                                             # placed from data, a bit off
    join(a, b)                                       # both ends blend onto their average mouth; bodies stay put
    emit(pool, a); emit(pool, b, first=a["ids"][-1])                                  # welded: one shared row
    j = junction(pool, c, [Arm(u, prof), ...], level, z_base)                         # mouths: j["mouths"][k]
    snap(s, "start", j["mouths"][k]); emit(pool, s, first=j["mouths"][k]["ids"])
    paint(pool, a, prof)                                                              # lines on the strip

Cross-section points (one side, from the axis out): axis, road1.. (STEP apart), then the side's own: gut_out (the
gutter's outer edge, the road's end; with a gutter), [pan], foot (the curb's foot), [face_top: under its chamfer],
top_front, [round0: the rounded back edge], back (the curb's back: where a sidewalk network joins); a side with no curb
ends in "open" (the road's edge). Each level of a profile has fixed point counts, so two profiles with the same
counts blend (a taper), join and weld.

Levels differ in material (street_looks.py), hardly in geometry: low the profile's corners, rows only where the path
bends; medium and high points 1 m apart (the lidar's gentle heave) and a chamfered, rounded curb. Paint (lines, stop
bars, crosswalks) lies PAINT_UP over the road as its own faces (looks paint_*).
"""
from __future__ import annotations

import numpy as np

from .spline_kit import *  # noqa: F401,F403  (the core: Pool, Path2, extrude, join, snap, emit, junction, end_cap, ...)
from .spline_kit import _at, along  # noqa: F401

GUTTER_W, CURB_TOP_W, ROLLED_RUN, RAMP_RUN = 0.30, 0.15, 0.10, 1.2  # SF standard gutter pan; the kit's curb; ADA 1:12
CHAMFER, ROUND_R = 0.015, 0.02  # a cast curb's face-top chamfer and rounded back edge
LIP_W = 0.30  # a lip (mountable, rolled) curb rises from the road over about a foot in common US standard plans
# MUTCD (2009) 3A.05-3B: normal lines 4-6 in (0.1 m), broken lines 10 ft dash / 30 ft gap (3 m / 9 m), double lines
# 4 in apart, stop lines 12-24 in (0.3 m) set 4 ft (1.2 m) before a crosswalk; SFMTA continental crosswalk bars 2 ft
# wide 2 ft apart across a 10 ft (3 m) crossing; bike lane lines 6 in (0.15 m)
LINE_W, DASH, GAP, DOUBLE_GAP, STOP_W, STOP_SET, XWALK, BAR_W, BIKE_LINE_W = 0.1, 3.0, 9.0, 0.1, 0.3, 1.2, 3.0, 0.6, 0.15
PAINT_UP = 0.005  # paint over the road: thermoplastic is ~3 mm; 5 mm keeps the depth buffer apart


# ---------------------------------------------------------------------------------------------------- the profile
class Side:
    """One side's attachments from the outer travel lane out, each optional: a parking lane, a bike lane, a
    shoulder (all road surface), a curb (kind "gutter": a gutter pan and a face, or "lip": a mountable rounded
    bump; and its height), a curb ramp (0..1: how far the curb is lowered here). What lies past the curb's back (a sidewalk, a lawn) is not the
    road's: a sidewalk network joins it there."""

    def __init__(self, parking=0.0, bike=0.0, shoulder=0.0, gutter=True, curb=None, ramp=0.0):
        self.parking, self.bike, self.shoulder = parking, bike, shoulder
        self.curb = curb
        self.gutter = bool(gutter and curb is not None)
        self.ramp = ramp
        # an edge line where a lane meets parking, a bike lane or a shoulder: set when the side is made, so a width
        # profile that narrows the parking to nothing keeps the line (the lines of a strip are the same all along)
        self.edge_line = parking > 0 or bike > 0 or shoulder > 0

    def spec(self):
        return {k: v for k, v in self.__dict__.items() if v not in (0, 0.0, None, False) and k != "edge_line"}


class Profile:
    """A street's cross-section: lanes per half (widths, right half then left), each half's Side, two-way or one-way
    (paint), the road's crown (distances from the curb's foot, heights over it: the measured median), the gutter's
    dip (its outer edge over its flow line). half[k]: the axis to the curb's foot, or to the road's edge."""

    def __init__(self, lanes=((3.3,), (3.3,)), sides=(None, None), two_way=True, crown=None, gutter_dip=0.0, paint=True):
        self.lanes = [list(lanes[0]), list(lanes[1])]
        self.sides = [s or Side() for s in sides]
        self.two_way = two_way
        self.crown = crown
        self.gutter_dip = gutter_dip
        self.paint = paint
        self.half = tuple(sum(self.lanes[k]) + s.parking + s.bike + s.shoulder + (GUTTER_W if s.gutter else 0.0) for k, s in enumerate(self.sides))

    @classmethod
    def simple(cls, half, curb=("gutter", 0.15), gutter=True, ramp=(0.0, 0.0), crown=None, gutter_dip=0.0):
        """A profile from half widths alone (no lane plan, no paint): a curb or None per side."""
        half = half if isinstance(half, (tuple, list)) else (half, half)
        curb = curb if isinstance(curb, list) else [curb, curb]
        sides = [Side(gutter=gutter, curb=curb[k], ramp=ramp[k]) for k in range(2)]
        lanes = [(max(half[k] - (GUTTER_W if sides[k].gutter else 0.0), 0.5),) for k in range(2)]
        return cls(lanes, sides, True, crown, gutter_dip, paint=False)

    def road_w(self, k):
        """The axis to the road's end on side k (the gutter's outer edge, or the curb's foot, or the road's edge)."""
        return self.half[k] - (GUTTER_W if self.sides[k].gutter else 0.0)

    def road_z(self, d_from_foot):
        """The road's height over the curb's foot (or the road's edge), d m in from it."""
        if self.crown is None:
            return self.gutter_dip + 0.02 * max(d_from_foot - GUTTER_W, 0.0)
        d, z = self.crown
        return float(np.interp(d_from_foot, d, z))

    def counts(self, level):
        """Points per part (fixed for the level and these widths): road points per side."""
        st = STEP[level]
        road = [1 if st is None else max(1, int(np.ceil(self.road_w(k) / st))) for k in range(2)]
        side = [0, 0]
        return {"road": road, "side": side}

    def side_points(self, level, k, n_side=None):
        """Side k (0 right, 1 left) from the road's end out: [name, offset from the curb's foot line / road's edge
        (+ out), height over the road at the curb, look of the span to the next point out]; the last point's look
        None. Both curb kinds fill the same slots (gut_out, [pan], foot, [face_top], top_front, [round0], back), so
        a street can turn from one to the other (blend) and join either:
          gutter  a gutter pan (GUTTER_W, falling to its flow line at the foot) and the curb's face, chamfered;
          lip     a mountable curb: a rounded bump rising from the road over LIP_W to its height, no gutter.
        A ramp (0..1) lowers either toward flush."""
        s = self.sides[k]
        if s.curb is None:
            return [["open", 0.0, 0.0, None]]
        kind, h0 = s.curb
        h = h0 * (1 - s.ramp)
        detail = level != "low"
        if kind == "lip":
            # a quarter-sine rise: toe, three quarters of the way up at its middle, the top, the back
            P = [["gut_out", -LIP_W, 0.0, "curb"]]
            if detail:
                P.append(["pan", -LIP_W * 2 / 3, 0.25 * h, "curb"])
            P.append(["foot", -LIP_W / 3, 0.6 * h, "curb"])
            if detail:
                P.append(["face_top", 0.0, 0.92 * h, "curb"])
            P.append(["top_front", CURB_TOP_W / 3, h, "curb"])
            if detail:
                P.append(["round0", CURB_TOP_W * 2 / 3, h, "curb"])
            P.append(["back", CURB_TOP_W, h, None])
        else:
            dip = self.gutter_dip if detail else 0.0
            P = [["gut_out", -GUTTER_W, dip, "gutter"]]
            if detail:
                P.append(["pan", -GUTTER_W / 2, dip * 0.4, "gutter"])  # the pan falls to its flow line at the foot
            P.append(["foot", 0.0, 0.0, "curb"])
            if detail:
                ch = min(CHAMFER, h / 3) if h > 0.01 else 0.0
                P.append(["face_top", 0.0, h - ch, "curb"])
                P.append(["top_front", ch, h, "curb"])
                P.append(["round0", CURB_TOP_W - ROUND_R * 0.3, h - ROUND_R * 0.05, "curb"])
            else:
                P.append(["top_front", 0.0, h, "curb"])
            P.append(["back", CURB_TOP_W, h, None])
        if s.ramp > 0:
            for p in P:
                if p[3] == "curb":
                    p[3] = "ramp"
        P[-1][3] = None
        return P

    def road_end(self, k):
        s = self.sides[k]
        return "gut_out" if s.gutter else ("foot" if s.curb is not None else "open")

    # the spline core's profile protocol
    core_look = "asphalt"

    def core_end(self, k):
        return self.road_end(k)

    def edge_kind(self, k):
        return "hard" if self.sides[k].curb is not None else "open"

    def carry_end(self, k):
        return "back"

    def outer(self, k):
        return (CURB_TOP_W, 0.0)

    def describe(self, k):
        return self.sides[k].spec()

    def half_points(self, level, k, counts):
        """Side k from the axis out: the road (the axis .. before the road's end), then the side's points."""
        w = self.road_w(k)
        n_r = counts["road"][k]
        road = [[f"road{i}" if i else "axis", w * i / n_r, self.road_z(self.half[k] - w * i / n_r), "asphalt"] for i in range(n_r)]
        side = [[n_, self.half[k] + o, z, lk] for n_, o, z, lk in self.side_points(level, k, counts["side"][k])]
        if self.sides[k].curb is None:
            side[0][2] = self.road_z(0.0)
        return road + side

    def section(self, level, counts=None):
        """The full cross-section, right edge to left edge: [name, signed offset (left +), height over the curb's
        foot, look of the span to the next point toward the left]."""
        c = counts or self.counts(level)
        R = self.half_points(level, 0, c)
        L = self.half_points(level, 1, c)
        out = []
        for i in range(len(R) - 1, 0, -1):
            out.append([f"R_{R[i][0]}", -R[i][1], R[i][2], R[i - 1][3]])
        out.append(["axis", 0.0, (R[0][2] + L[0][2]) / 2, L[0][3]])
        for i in range(1, len(L)):
            out.append([f"L_{L[i][0]}", L[i][1], L[i][2], L[i][3]])
        return out

    def side_section(self, level, k, counts=None):
        c = counts or self.counts(level)
        return self.side_points(level, k, c["side"][k])

    def lines(self):
        """The paint along this street: [offset (left +), width, colour, dashed]. Two-way: a double yellow centre
        line; one-way: a broken white line between its halves. Broken white lines between lanes of a half; a solid
        white edge line where a lane meets parking, a bike lane or a shoulder; a bike lane's outer line where
        parking lies beyond it."""
        if not self.paint:
            return []
        out = []
        if self.lanes[0] and self.lanes[1]:
            if self.two_way:
                out += [[-(DOUBLE_GAP + LINE_W) / 2, LINE_W, "yellow", False], [(DOUBLE_GAP + LINE_W) / 2, LINE_W, "yellow", False]]
            else:
                out.append([0.0, LINE_W, "white", True])
        for k, sign in ((0, -1), (1, 1)):
            o = 0.0
            for i, w in enumerate(self.lanes[k]):
                o += w
                if i < len(self.lanes[k]) - 1:
                    out.append([sign * o, LINE_W, "white", True])
            s = self.sides[k]
            if s.edge_line:
                lw = BIKE_LINE_W if s.bike > 0 else LINE_W
                out.append([sign * (o + lw / 2), lw, "white", False])
            if s.bike > 0 and s.parking > 0:
                out.append([sign * (o + s.bike - BIKE_LINE_W / 2), BIKE_LINE_W, "white", False])
        return out

    def lane_centres(self):
        """Each travel lane's centre offset (left +) and width: the tyre bands run along them."""
        out = []
        for k, sign in ((0, -1), (1, 1)):
            o = 0.0
            for w in self.lanes[k]:
                out.append((sign * (o + w / 2), w))
                o += w
        return out


def paint(pool, strip, profile, stop_bar=(False, False), crosswalk=(False, False)):
    """profile: a Profile, or profile(s) -> Profile along the strip (a width profile: the lines follow it)."""
    prof_at = profile if callable(profile) else (lambda s: profile)
    return _paint(pool, strip, prof_at, stop_bar, crosswalk)


def _paint(pool, strip, prof_at, stop_bar, crosswalk):
    """The profile's lines along a strip, PAINT_UP over its road: broken lines as dashes from the strip's start; at
    each end, optionally, a crosswalk (continental bars across the road) and a stop bar on the lanes coming in, 1.2 m
    before it (the lines stop at it). Its own faces (paint_white, paint_yellow), vertices at the strip's rows and at
    every dash end, on the strip's own points (so it moves with a join)."""
    S = strip["s"]
    lines = prof_at(S[0]).lines()
    if not lines:
        return 0
    s_from, s_to = S[0], S[-1]
    off_at = lambda k, s: prof_at(s).lines()[k][0]
    cut0 = (XWALK if crosswalk[0] else 0.0) + (STOP_SET + STOP_W if (stop_bar[0] or crosswalk[0]) else 0.0)
    cut1 = (XWALK if crosswalk[1] else 0.0) + (STOP_SET + STOP_W if (stop_bar[1] or crosswalk[1]) else 0.0)
    a, b = s_from + cut0, s_to - cut1
    n = 0

    def quad(s1, s2, o1, o2, look):
        nonlocal n
        P = [_at(strip, s1, o1), _at(strip, s1, o2), _at(strip, s2, o2), _at(strip, s2, o1)]
        for p in P:
            p[2] += PAINT_UP
        pool.free_quad(P, look, [(s1, o1), (s1, o2), (s2, o2), (s2, o1)])
        n += 1

    def quad2(s1, s2, o1a, o2a, o1b, o2b, look):
        nonlocal n
        P = [_at(strip, s1, o1a), _at(strip, s1, o2a), _at(strip, s2, o2b), _at(strip, s2, o1b)]
        for p in P:
            p[2] += PAINT_UP
        pool.free_quad(P, look, [(s1, o1a), (s1, o2a), (s2, o2b), (s2, o1b)])
        n += 1

    def strip_(s_lo, s_hi, o, w, look, k=None):
        ss = np.r_[s_lo, S[(S > s_lo) & (S < s_hi)], s_hi]
        for s1, s2 in zip(ss[:-1], ss[1:]):
            o1 = o if k is None else off_at(k, s1)
            o2 = o if k is None else off_at(k, s2)
            quad2(s1, s2, o1 - w / 2, o1 + w / 2, o2 - w / 2, o2 + w / 2, look)

    for k, (o, w, col, dashed) in enumerate(lines):
        if dashed:
            for d0 in np.arange(a, b, DASH + GAP):
                strip_(d0, min(d0 + DASH, b), o, w, f"paint_{col}", k)
        else:
            strip_(a, b, o, w, f"paint_{col}", k)
    profile = prof_at(S[0])
    road_r, road_l = -profile.road_w(0), profile.road_w(1)
    for end in (0, 1):
        xw, sb = crosswalk[end], stop_bar[end] or crosswalk[end]
        if xw:
            s_cw = s_from if end == 0 else s_to - XWALK
            nb = int((road_l - road_r) // (2 * BAR_W))
            for k in range(nb):
                o = road_r + (k + 0.5) * (road_l - road_r) / nb
                strip_(s_cw, s_cw + XWALK, o, BAR_W, "paint_white")
        if sb:
            # the lanes coming in: at the start, traffic heading back along the strip drives on its left half
            # (its right, facing the start); at the end, the right half
            s_sb = s_from + (XWALK if xw else 0.0) + STOP_SET if end == 0 else s_to - (XWALK if xw else 0.0) - STOP_SET - STOP_W
            pe = prof_at(s_from if end == 0 else s_to)
            lo, hi = (0.0, pe.road_w(1)) if end == 0 else (-pe.road_w(0), 0.0)
            quad(s_sb, s_sb + STOP_W, lo, hi, "paint_white")
    pool.step("paint", piece=strip["name"], lines=len(lines), quads=n)
    return n
