"""Detail levels of a cooked asset: visual_medium.glb and visual_low.glb beside its visual.glb (python levels.py <asset dir>...)."""

from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

import numpy as np

# each level keeps a quarter of the triangles of the one before (the usual LOD chain: half the detail across each axis)
LEVELS = {"high": 1.0, "medium": 0.25, "low": 0.0625}


def parts(glb: Path) -> list[dict[str, Any]]:
    """Every mesh of a GLB in the file's frame: vertices, faces, uv (or None), rgba and base color image (or None)."""
    import trimesh

    scene = trimesh.load(str(glb), force="scene")
    out = []
    for mesh in scene.dump(concatenate=False):
        if not isinstance(mesh, trimesh.Trimesh) or not len(mesh.faces):
            continue
        visual = mesh.visual
        uv = getattr(visual, "uv", None)
        material = getattr(visual, "material", None)
        image = getattr(material, "baseColorTexture", None) if material is not None else None
        factor = getattr(material, "baseColorFactor", None) if material is not None else None
        if factor is None and material is not None and hasattr(material, "main_color"):
            factor = material.main_color
        if factor is None and isinstance(visual, trimesh.visual.ColorVisuals):
            factor = visual.main_color
        rgba = (np.asarray(factor if factor is not None else [200, 200, 200, 255], dtype=float)[:4] / 255.0).tolist()
        out.append({
            "vertices": np.asarray(mesh.vertices, dtype=np.float64),
            "faces": np.asarray(mesh.faces, dtype=np.int64),
            "uv": None if uv is None or image is None else np.asarray(uv, dtype=np.float64),
            "rgba": rgba,
            "image": image,
        })
    return out


def flat(vertices: np.ndarray) -> bool:
    """Whether the points all lie in one plane."""
    centered = np.asarray(vertices, dtype=np.float64) - np.mean(vertices, axis=0)
    spread = np.linalg.svd(centered, compute_uv=False)
    return len(spread) < 3 or spread[-1] <= np.finfo(np.float32).eps * spread[0]


def simplified(part: dict[str, Any], keep: float) -> dict[str, Any]:
    """The part with about ``keep`` of its triangles (quadric decimation), each vertex the uv of its nearest original."""
    if keep >= 1.0 or len(part["faces"]) < 64:
        return part
    import fast_simplification
    from scipy.spatial import cKDTree

    vertices, faces = fast_simplification.simplify(part["vertices"].astype(np.float32), part["faces"].astype(np.int32), target_reduction=1.0 - keep)
    # collapsed flat (MuJoCo can't take a mesh with no thickness): this part stays as it was
    if flat(vertices) and not flat(part["vertices"]):
        return part
    uv = None
    image = part["image"]
    if part["uv"] is not None:
        _, nearest = cKDTree(part["vertices"]).query(vertices)
        uv = part["uv"][nearest]
        # its texture shrinks with it: as many texels per triangle as before
        scale = float(np.sqrt(keep))
        image = image.resize((max(1, round(image.width * scale)), max(1, round(image.height * scale))))
    return {**part, "vertices": np.asarray(vertices, dtype=np.float64), "faces": np.asarray(faces, dtype=np.int64), "uv": uv, "image": image}


def write_glb(path: Path, level: list[dict[str, Any]]) -> None:
    import trimesh

    scene = trimesh.Scene()
    for k, part in enumerate(level):
        mesh = trimesh.Trimesh(vertices=part["vertices"], faces=part["faces"], process=False)
        material = trimesh.visual.material.PBRMaterial(
            baseColorFactor=[int(round(c * 255)) for c in part["rgba"]],
            baseColorTexture=part["image"] if part["uv"] is not None else None,
            metallicFactor=0.0,
            roughnessFactor=0.8,
        )
        mesh.visual = trimesh.visual.TextureVisuals(uv=part["uv"], material=material)
        scene.add_geometry(mesh, geom_name=f"part_{k}")
    path.write_bytes(scene.export(file_type="glb"))


def error(original: list[dict[str, Any]], level: list[dict[str, Any]]) -> float:
    """How far (m) the level strays from the original: the largest distance from an original vertex to the level's nearest."""
    from scipy.spatial import cKDTree

    worst = 0.0
    for full, coarse in zip(original, level):
        if len(coarse["vertices"]) and len(full["vertices"]):
            distances, _ = cKDTree(coarse["vertices"]).query(full["vertices"])
            worst = max(worst, float(distances.max()))
    return worst


def bake(asset_dir: Path) -> list[dict[str, Any]]:
    """Write visual_<level>.glb for each level below high and list every level (file, triangles, error) in meta.json."""
    import json

    asset_dir = Path(asset_dir)
    source = parts(asset_dir / "visual.glb")
    levels = []
    for name, keep in LEVELS.items():
        level = [simplified(part, keep) for part in source]
        if keep < 1.0:
            write_glb(asset_dir / level_file(name), level)
        levels.append({
            "name": name,
            "file": level_file(name),
            "triangles": int(sum(len(part["faces"]) for part in level)),
            "error": round(error(source, level), 5),
        })
    meta_path = asset_dir / "meta.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta["levels"] = levels
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    return levels


def level_file(name: str) -> str:
    return "visual.glb" if name == "high" else f"visual_{name}.glb"


if __name__ == "__main__":
    for folder in sys.argv[1:]:
        print(folder, bake(Path(folder)))
