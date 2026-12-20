"""The spline kinds' materials, made reproducibly from CC0 scans (ambientCG) into assets/spline_materials:

    uv run --project cooker python -m spline_builder.materials [OUT_DIR] [--photo asphalt=98,95,90 --photo sidewalk=...]

Each set is downloaded once (its ambientCG zip, into ~/.cache/spline_builder/src), then:
  - every map high-passed at a quarter of its own repeat, so no blotch survives to repeat across a street;
  - its colour's mean set to the photographed colour (--photo NAME=r,g,b, sRGB 0-255: the ground as photographed;
    default the scan's own), which also removes a scan's colour cast;
  - asphalt re-tiled stochastically (Heitz & Neyret 2018, baked: a 1 m lattice, each vertex a random place in the
    scan, variance-preserving blends) to a 16 m repeat: its 2.5 m period is gone;
  - sidewalk re-laid by whole 1.5 m slabs from random places to a 15 m repeat (the joints run on across it);
  - the high sidewalk (from the 2K scan): smooth poured slabs (mottling over ~12 cm removed, the rest at 45%), a
    tone per slab (+-2%), tooled joints 8 mm wide (darker, a V in the normal), a smooth trowelled margin 5 cm along
    each joint, a broom finish across the walk (fine grooves in the normal and roughness), 12 m a repeat;
  - the curb (1.1 m) and the high curb (3 m sections, a tooled joint each), the gutter pan a shade darker;
  - the paint line (white, lightly worn) and the detectable warning panel (ADA 705: 30 mm truncated domes 50 mm apart,
    Federal yellow FED-STD-595 33538).
Writes OUT_DIR/*.jpg|png and OUT_DIR/materials.json: {level: {look: {color, normal?, roughness?, tile_m, tint,
alpha?}}} (files relative to it), each set's source, licence and recipe in OUT_DIR/SOURCES.json.
Levels: low flat colours; medium a colour texture alone; high the full PBR set.
"""
from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
import urllib.request
import zipfile

import numpy as np
from PIL import Image
from scipy import ndimage

CACHE = Path.home() / ".cache" / "spline_builder" / "src"
ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "assets" / "spline_materials"
PX_M = 256  # the re-tiled sets' pixels a metre (3.9 mm a pixel)
REPEAT = {"asphalt": 16.0, "sidewalk": 15.0}
SIDEWALK_HI_M, SIDEWALK_HI_PX = 12.0, 4096
CURB_JOINT_M = 3.0  # cast curb sections 10 ft long
WARNING_RGB = (245, 187, 0)  # Federal yellow (FED-STD-595 33538), the usual cast-in warning panel
SETS = {  # name: (ambientCG asset, resolution, the scan's size in metres)
    "asphalt": ("Asphalt025C", "1K", 2.5),
    "sidewalk": ("Concrete042A", "1K", 2.0),
    "sidewalk_hi": ("Concrete042A", "2K", 2.0),
    "curb": ("Concrete034", "1K", 1.1),
}
FLAT = {"asphalt": (0.085, 0.085, 0.09), "gutter": (0.36, 0.35, 0.33), "curb": (0.5, 0.49, 0.46), "slab": (0.42, 0.41, 0.39),
        "ramp": (0.46, 0.45, 0.42), "paint_white": (0.8, 0.8, 0.78), "paint_yellow": (0.75, 0.55, 0.08)}


# ---------------------------------------------------------------- images (RGB float arrays, 0-255)
def _read(path, gray=False):
    im = Image.open(path).convert("L" if gray else "RGB")
    return np.asarray(im, np.float32)


def _write(path, a, quality=85):
    a = np.clip(a, 0, 255).astype(np.uint8)
    Image.fromarray(a).save(path, quality=quality) if str(path).endswith(".jpg") else Image.fromarray(a).save(path)


def _resize(a, w, h):
    if a.ndim == 2:
        return np.asarray(Image.fromarray(a).resize((w, h), Image.LANCZOS), np.float32)
    return np.dstack([np.asarray(Image.fromarray(a[..., k]).resize((w, h), Image.LANCZOS), np.float32) for k in range(a.shape[2])])


def _blur_wrap(a, sigma):
    """A Gaussian blur of a tiling image wrapping round its edges; a wide one on the image shrunk (keeps nothing finer)."""
    h, w = a.shape[:2]
    k = max(1, int(sigma // 4))
    small = _resize(a, max(1, w // k), max(1, h // k)) if k > 1 else a
    s = sigma / k
    out = ndimage.gaussian_filter(small, (s, s) + ((0,) if small.ndim == 3 else ()), mode="wrap")
    return _resize(out, w, h) if k > 1 else out


def _highpass(a, px):
    """The image less its blur at a quarter of px (its repeat), plus its mean."""
    mean = a.reshape(-1, a.shape[-1] if a.ndim == 3 else 1).mean(0)
    return a - _blur_wrap(a, px / 4 / 3) + mean


def _normalise_normals(n):
    v = n / 127.5 - 1.0
    v = v / np.maximum(np.linalg.norm(v, axis=2, keepdims=True), 1e-6)
    return (v + 1.0) * 127.5


def _download(asset, res):
    """An ambientCG set's colour, normal (GL), roughness and AO maps, downloaded once."""
    folder = CACHE / f"{asset}_{res}"
    if not any(folder.glob("*_Color.jpg")):
        folder.mkdir(parents=True, exist_ok=True)
        data = urllib.request.urlopen(urllib.request.Request(f"https://ambientcg.com/get?file={asset}_{res}-JPG.zip", headers={"User-Agent": "Mozilla/5.0"}), timeout=300).read()
        z = zipfile.ZipFile(io.BytesIO(data))
        for n in z.namelist():
            if n.endswith(("_Color.jpg", "_NormalGL.jpg", "_Roughness.jpg", "_AmbientOcclusion.jpg")):
                (folder / Path(n).name).write_bytes(z.read(n))
    pick = lambda key: next(folder.glob(f"*_{key}.jpg"), None)
    return {"color": pick("Color"), "normal": pick("NormalGL"), "roughness": pick("Roughness"), "ao": pick("AmbientOcclusion")}


def _synth(src, out_px, cell_px, rng, snap_px=None, rows=256):
    """A larger tile without the source's period (stochastic tiling, Heitz & Neyret 2018, baked): a triangular
    lattice cell_px apart, each vertex a random offset into the source, each pixel the variance-preserving blend
    of its three vertices' samples; snap_px: whole cells on that grid instead (slabs keep their joints)."""
    h, w = src.shape[:2]
    chans = src.shape[2] if src.ndim == 3 else 1
    s3 = src.reshape(h, w, chans).astype(np.float32)
    out = np.empty((out_px, out_px, chans), np.float32)
    m = int(round(out_px / cell_px))
    off = rng.integers(0, max(h, w), size=(m + 2, m + 2, 2))
    mean = s3.reshape(-1, chans).mean(0)
    for y0 in range(0, out_px, rows):
        yy, xx = np.mgrid[y0: min(out_px, y0 + rows), 0:out_px].astype(np.float32)
        if snap_px:
            k = int(round(cell_px / snap_px)) * snap_px
            mm = out_px // k
            o = (off[(xx // k).astype(int) % mm, (yy // k).astype(int) % mm] // snap_px) * snap_px
            out[y0: y0 + len(yy)] = s3[((yy + o[..., 1]) % h).astype(int), ((xx + o[..., 0]) % w).astype(int)]
            continue
        u = xx / cell_px - yy / (cell_px * np.sqrt(3) / 2) * 0.5
        v = yy / (cell_px * np.sqrt(3) / 2)
        iu, iv = np.floor(u).astype(int), np.floor(v).astype(int)
        fu, fv = u - iu, v - iv
        up = (fu + fv) > 1
        verts = [(iu + up, iv + up), (iu + 1, iv), (iu, iv + 1)]
        W = [np.where(up, fu + fv - 1, 1 - fu - fv), np.where(up, 1 - fv, fu), np.where(up, 1 - fu, fv)]
        acc = np.zeros(yy.shape + (chans,), np.float32)
        norm = np.zeros(yy.shape, np.float32)
        for (a, b), wt in zip(verts, W):
            o = off[a % m, b % m]
            samp = s3[((yy + o[..., 1]) % h).astype(int), ((xx + o[..., 0]) % w).astype(int)]
            w2 = wt.astype(np.float32) ** 2
            acc += w2[..., None] * (samp - mean)
            norm += w2 ** 2
        out[y0: y0 + len(yy)] = acc / np.sqrt(norm)[..., None] + mean
    return out if src.ndim == 3 else out[..., 0]


# ---------------------------------------------------------------- the sets
def make_set(name, out, photo=None):
    asset, res, size_m = SETS[name]
    f = _download(asset, res)
    maps = {}
    for key in ("color", "normal", "roughness"):
        a = _read(f[key], gray=(key == "roughness"))
        hp = _highpass(a, a.shape[1])
        if key == "color" and photo is not None:
            hp = hp * (np.asarray(photo, float) / np.maximum(hp.reshape(-1, 3).mean(0), 1e-3))[None, None]
        if key == "normal":
            hp = _normalise_normals(hp)
        maps[key] = hp
    src_px_m = maps["color"].shape[1] / size_m
    if name in REPEAT:
        n_out = int(round(REPEAT[name] * PX_M))
        for key, a in maps.items():
            w = int(round(a.shape[1] * PX_M / src_px_m))
            s = _resize(a, w, w)
            rng = np.random.default_rng(11)
            if name == "sidewalk":
                slab = int(round(1.5 * PX_M))
                o = _synth(s, n_out, slab, rng, snap_px=slab)
            else:
                o = _synth(s, n_out, PX_M * 1.0, rng)
            maps[key] = _normalise_normals(o) if key == "normal" else o
    for key, a in maps.items():
        _write(out / f"{name}_{key}.jpg", a)
    return {"source": f"https://ambientcg.com/a/{asset}", "licence": "CC0 1.0 (ambientCG)", "resolution": res,
            "repeat_m": REPEAT.get(name, size_m), "photo_rgb": photo}


def make_sidewalk_high(out, photo=None):
    """See the module's doc: smooth slabs, joints, margins, broom."""
    asset, res, size_m = SETS["sidewalk_hi"]
    f = _download(asset, res)
    col, nrm = _read(f["color"]), _read(f["normal"])
    rough, ao = _read(f["roughness"], True), _read(f["ao"], True) if f["ao"] else None
    n_src = col.shape[1]
    col = _highpass(col, n_src / 4)
    m = col.reshape(-1, 3).mean(0)
    col = m + (col - m) * 0.45
    if photo is not None:
        col = col * (np.asarray(photo, float) / np.maximum(col.reshape(-1, 3).mean(0), 1e-3))[None, None]
    if ao is not None:
        col = col * (0.85 + 0.15 * ao[..., None] / 255.0)
    nrm = _normalise_normals(_highpass(nrm, n_src))
    rough = _highpass(rough, n_src)
    px_m = SIDEWALK_HI_PX / SIDEWALK_HI_M
    w = int(round(n_src * px_m / (n_src / size_m)))
    col, nrm, rough = _resize(col, w, w), _resize(nrm, w, w), _resize(rough, w, w)
    N, slab = SIDEWALK_HI_PX, int(round(1.5 * px_m))
    rng = np.random.default_rng(23)
    oc, on, orr = np.empty((N, N, 3), np.float32), np.empty((N, N, 3), np.float32), np.empty((N, N), np.float32)
    for i in range(N // slab):
        for j in range(N // slab):
            yy = (np.arange(slab) + rng.integers(0, w)) % w
            xx = (np.arange(slab) + rng.integers(0, w)) % w
            tone = 1.0 + rng.uniform(-0.02, 0.02)
            oc[i * slab:(i + 1) * slab, j * slab:(j + 1) * slab] = col[np.ix_(yy, xx)] * tone
            on[i * slab:(i + 1) * slab, j * slab:(j + 1) * slab] = nrm[np.ix_(yy, xx)]
            orr[i * slab:(i + 1) * slab, j * slab:(j + 1) * slab] = rough[np.ix_(yy, xx)]
    g = np.arange(N) % slab
    d1 = np.minimum(g, slab - g) / px_m
    dy, dx = np.meshgrid(d1, d1, indexing="ij")
    d = np.minimum(dx, dy)
    jw, margin = 0.004, 0.05
    joint, band = d < jw, (d >= jw) & (d < jw + margin)
    lines = ndimage.gaussian_filter1d(rng.normal(0, 1, N).astype(np.float32), 1.2)
    broom = np.tile(lines[None, :], (N, 1)) + ndimage.gaussian_filter(rng.normal(0, 1, (N, N)).astype(np.float32), 3) * 0.3
    broom = broom / max(np.abs(broom).max(), 1e-6)
    v = on / 127.5 - 1.0  # x, y, z (OpenGL)
    body = ~(joint | band)
    v[..., 0] += np.where(body, np.gradient(broom, axis=1) * 2.5, 0)
    sx = np.where(g[None, :] < slab / 2, 1.0, -1.0) * np.ones((N, 1))
    sy = np.where(g[:, None] < slab / 2, 1.0, -1.0) * np.ones((1, N))
    v[..., 0] += np.where(dx <= dy, -sx * 0.8 * np.exp(-(dx / (jw * 1.5)) ** 2), 0)
    v[..., 1] += np.where(dy < dx, sy * 0.8 * np.exp(-(dy / (jw * 1.5)) ** 2), 0)
    v[band] = v[band] * 0.35 + np.array([0, 0, 1], np.float32) * 0.65
    v = v / np.maximum(np.linalg.norm(v, axis=2, keepdims=True), 1e-6)
    # the joint soft-edged (a 1.5x wide falloff): a hard 2-pixel line aliases into dashes when it is drawn small
    jp = np.exp(-(d / (jw * 1.5)) ** 2)
    oc *= (1.0 - 0.45 * jp)[..., None]
    oc[band] *= 1.04
    orr = np.where(joint, np.minimum(orr * 1.3, 255), np.where(band, orr * 0.75, orr * (1.0 + 0.08 * broom)))
    _write(out / "sidewalk_hi_color.jpg", oc)
    _write(out / "sidewalk_hi_normal.jpg", (v + 1.0) * 127.5)
    _write(out / "sidewalk_hi_roughness.jpg", orr)
    return {"source": f"https://ambientcg.com/a/{asset}", "licence": "CC0 1.0 (ambientCG)", "resolution": res, "repeat_m": SIDEWALK_HI_M, "photo_rgb": photo}


def make_curb_high(out):
    col, nrm, rough = _read(out / "curb_color.jpg"), _read(out / "curb_normal.jpg"), _read(out / "curb_roughness.jpg", True)
    px_m = col.shape[1] / SETS["curb"][2]
    n = int(round(CURB_JOINT_M * px_m))
    reps = int(np.ceil(n / col.shape[1])) + 1
    col, nrm, rough = (np.tile(x, (1, reps) + ((1,) if x.ndim == 3 else ()))[:, :n] for x in (col, nrm, rough))
    u = np.arange(n) / px_m
    joint = np.minimum(u, CURB_JOINT_M - u) < 0.003
    col[:, joint] *= 0.55
    v = nrm / 127.5 - 1
    v[:, joint, 0] += 0.8 * np.where(u < CURB_JOINT_M / 2, 1.0, -1.0)[joint]
    v = v / np.maximum(np.linalg.norm(v, axis=2, keepdims=True), 1e-6)
    rough[:, joint] = np.minimum(rough[:, joint] * 1.3, 255)
    _write(out / "curb_hi_color.jpg", col)
    _write(out / "curb_hi_normal.jpg", (v + 1) * 127.5)
    _write(out / "curb_hi_roughness.jpg", rough)
    _write(out / "gutter_color.jpg", _read(out / "curb_color.jpg") * np.array([0.9, 0.86, 0.82])[None, None])


def make_paint_and_warning(out, px=1024):
    rng = np.random.default_rng(7)
    n = ndimage.gaussian_filter(rng.random((1024, 128)).astype(np.float32), (12, 3), mode="wrap")
    n = (n - n.min()) / max(np.ptp(n), 1e-6)
    a = 0.35 + 0.65 * np.clip((n - 0.12) * 3.0, 0, 1) * np.where(rng.random((1024, 128)) < 0.07, 0.2, 1.0)
    _write(out / "paint_worn.png", np.dstack([np.full((1024, 128, 3), 255.0) * (0.85 + 0.15 * n[..., None]), a * 255]))
    tile, pitch, base, top = 0.3, 0.05, 0.030, 0.015  # ADA 705.1
    yy, xx = np.mgrid[0:px, 0:px].astype(np.float32) * (tile / px)
    r = np.hypot((xx % pitch) - pitch / 2, (yy % pitch) - pitch / 2)
    h = np.clip((base / 2 - r) / ((base - top) / 2), 0, 1)
    col = np.ones((px, px, 3), np.float32) * np.array(WARNING_RGB, np.float32) * (1.0 - 0.12 * ((h > 0) & (h < 1)))[..., None]
    _write(out / "warning_color.png", col)
    grime = ndimage.gaussian_filter(rng.random((px, px)).astype(np.float32), px / 40, mode="wrap")
    grime = (grime - grime.min()) / max(np.ptp(grime), 1e-6)
    _write(out / "warning_worn_color.png", col * (1.0 + 0.06 * (h >= 1))[..., None] * (1.0 - 0.06 * grime * (h == 0))[..., None])
    gy, gx = np.gradient(h * 0.005, tile / px)
    v = np.dstack([-gx, gy, np.ones_like(gx)])
    _write(out / "warning_normal.png", (v / np.linalg.norm(v, axis=2, keepdims=True) + 1) * 127.5)


def materials_json():
    """The looks per level, files relative to the folder."""
    own = lambda n, t: {"color": f"{n}_color.jpg", "normal": f"{n}_normal.jpg", "roughness": f"{n}_roughness.jpg", "tile_m": t}
    col = lambda n, t: {"color": f"{n}_color.jpg", "tile_m": t}
    low = {k: {"tint": list(v)} for k, v in FLAT.items()}
    low["warning"] = {"tint": [round(((c / 255 + 0.055) / 1.055) ** 2.4, 4) for c in WARNING_RGB]}
    medium = {"asphalt": col("asphalt", REPEAT["asphalt"]), "slab": col("sidewalk", REPEAT["sidewalk"]), "ramp": col("sidewalk", REPEAT["sidewalk"]),
              "curb": col("curb", 1.1), "gutter": {"color": "gutter_color.jpg", "tile_m": 1.1}, "warning": {"color": "warning_color.png", "tile_m": 0.3}}
    high = {"asphalt": own("asphalt", REPEAT["asphalt"]), "slab": own("sidewalk_hi", SIDEWALK_HI_M), "ramp": own("sidewalk_hi", SIDEWALK_HI_M),
            "curb": own("curb_hi", CURB_JOINT_M), "gutter": {**own("curb", 1.1), "color": "gutter_color.jpg"},
            "warning": {"color": "warning_worn_color.png", "normal": "warning_normal.png", "tile_m": 0.3},
            "paint_white": {"color": "paint_worn.png", "alpha": True, "tile_m": 3.0, "tint": list(FLAT["paint_white"])},
            "paint_yellow": {"color": "paint_worn.png", "alpha": True, "tile_m": 3.0, "tint": list(FLAT["paint_yellow"])}}
    for lv in (medium, high):
        for k, v in lv.items():
            v.setdefault("tint", list(FLAT.get(k, (0.5, 0.5, 0.5))) if k != "warning" else low["warning"]["tint"])
            if k in ("asphalt", "gutter"):
                v["world_uv"] = True
    return {"low": low, "medium": medium, "high": high}


def make_all(out=OUT, photo=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    photo = photo or {}
    sources = {}
    for name in ("asphalt", "sidewalk", "curb"):
        sources[name] = make_set(name, out, photo.get(name))
    sources["sidewalk_hi"] = make_sidewalk_high(out, photo.get("sidewalk"))
    make_curb_high(out)
    make_paint_and_warning(out)
    sources["paint_and_warning"] = {"source": "made here (spline_builder/materials.py)", "licence": "CC0 1.0"}
    (out / "materials.json").write_text(json.dumps(materials_json(), indent=1) + "\n")
    (out / "SOURCES.json").write_text(json.dumps({"how": __doc__, "sets": sources}, indent=1) + "\n")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", nargs="?", default=str(OUT))
    ap.add_argument("--photo", action="append", default=[], help="NAME=r,g,b (sRGB 0-255): a set's photographed colour")
    a = ap.parse_args(argv)
    photo = {k: [float(x) for x in v.split(",")] for k, v in (p.split("=") for p in a.photo)}
    print(make_all(a.out, photo))


if __name__ == "__main__":
    main()
