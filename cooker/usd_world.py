"""World Builder's USD: worlds written as scenes sim2 loads, any USD read back as a world, imports, export, checks."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom, UsdLux, UsdPhysics, UsdShade, UsdUtils, Vt

WB = "dim_world_builder"
SPAWN_API = "DimosSpawnAPI"
# sim2's collision group: its lidars cast on groups 0 and 3, its cameras skip guide prims
COLLISION_GROUP = 1
USD_SUFFIXES = {".usd", ".usda", ".usdc", ".usdz"}
FORMAT = "dim-world-builder.usd.v1"
# what cached layers (assets, hills, meshes) are kept by besides their content: this writer's own code, so a change to it remakes them
WRITER = hashlib.sha256(Path(__file__).read_bytes() + (Path(__file__).parent / "levels.py").read_bytes()).hexdigest()


# ---------------------------------------------------------------- small helpers


def _name(text: str, fallback: str = "prim") -> str:
    """A valid USD prim name."""
    out = re.sub(r"[^A-Za-z0-9_]", "_", text or "")
    if not out:
        out = fallback
    if out[0].isdigit():
        out = f"_{out}"
    return out


def _quat(q: Iterable[float]) -> Gf.Quatf:
    """[x, y, z, w] -> Gf.Quatf(w, x, y, z)"""
    x, y, z, w = (float(v) for v in q)
    return Gf.Quatf(w, Gf.Vec3f(x, y, z))


def _quatd(q: Iterable[float]) -> Gf.Quatd:
    x, y, z, w = (float(v) for v in q)
    return Gf.Quatd(w, Gf.Vec3d(x, y, z))


def _rigid(position: Iterable[float], rotation: Iterable[float]) -> Gf.Matrix4d:
    """Row-vector matrix (USD's convention): rotate, then translate."""
    m = Gf.Matrix4d(1.0)
    m.SetRotateOnly(Gf.Rotation(_quatd(rotation)))
    m.SetTranslateOnly(Gf.Vec3d(*[float(v) for v in position]))
    return m


def _scale(scale: Iterable[float]) -> Gf.Matrix4d:
    return Gf.Matrix4d(1.0).SetScale(Gf.Vec3d(*[float(v) for v in scale]))


def _decompose(m: Gf.Matrix4d) -> tuple[list[float], list[float], list[float]]:
    """position, rotation [x, y, z, w], scale of a matrix (shear dropped)."""
    t = Gf.Transform(m)
    q = t.GetRotation().GetQuat()
    imaginary = q.GetImaginary()
    position = [float(v) for v in t.GetTranslation()]
    rotation = [float(imaginary[0]), float(imaginary[1]), float(imaginary[2]), float(q.GetReal())]
    scale = [float(v) for v in t.GetScale()]
    return position, rotation, scale


def _set_pose(xformable: UsdGeom.Xformable, position: Iterable[float], rotation: Iterable[float] | None = None) -> None:
    xformable.AddTranslateOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Vec3d(*[float(v) for v in position]))
    if rotation is not None and any(abs(float(a) - b) > 1e-12 for a, b in zip(rotation, (0, 0, 0, 1))):
        xformable.AddOrientOp(UsdGeom.XformOp.PrecisionFloat).Set(_quat(rotation))


def _custom(prim: Usd.Prim, key: str, value: Any) -> None:
    prim.SetCustomDataByKey(f"{WB}:{key}", json.dumps(value, separators=(",", ":")))


def _read_custom(prim: Usd.Prim, key: str) -> Any:
    """A WB value from the prim's customData (strongest opinion), or None."""
    raw = prim.GetCustomDataByKey(f"{WB}:{key}")
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _applies(prim: Usd.Prim, schema: str) -> bool:
    """Whether the prim applies an API schema, registered with this USD or not."""
    if schema in prim.GetAppliedSchemas():
        return True
    for spec in prim.GetPrimStack():
        info = spec.GetInfo("apiSchemas") if spec.HasInfo("apiSchemas") else None
        if info is None:
            continue
        if schema in list(info.GetAddedOrExplicitItems()):
            return True
    return False


def _write_whole(out: Path, write: Any) -> None:
    """Write through a temporary file next to ``out`` so a reader sees all of it or none."""
    out.parent.mkdir(parents=True, exist_ok=True)
    handle, partial = tempfile.mkstemp(dir=out.parent, prefix=f".{out.name}.", suffix=out.suffix)
    os.close(handle)
    try:
        write(Path(partial))
        # mkstemp makes it private; a scene is an ordinary file
        os.chmod(partial, 0o644)
        Path(partial).replace(out)
    finally:
        if os.path.exists(partial):
            os.remove(partial)


# ---------------------------------------------------------------- materials


class Materials:
    """One UsdPreviewSurface per color (and per texture) under <root>/Materials."""

    def __init__(self, stage: Usd.Stage, root: Sdf.Path) -> None:
        self.stage = stage
        self.scope = root.AppendChild("Materials")
        self.made: dict[str, UsdShade.Material] = {}

    def get(self, rgba: Iterable[float], texture: str | None = None) -> UsdShade.Material:
        r, g, b, a = (float(v) for v in rgba)
        key = f"{r:.4f}_{g:.4f}_{b:.4f}_{a:.4f}_{texture or ''}"
        if key in self.made:
            return self.made[key]
        UsdGeom.Scope.Define(self.stage, self.scope)
        digest = hashlib.sha1(key.encode()).hexdigest()[:10]
        material = UsdShade.Material.Define(self.stage, self.scope.AppendChild(f"m_{digest}"))
        shader = UsdShade.Shader.Define(self.stage, material.GetPath().AppendChild("PreviewSurface"))
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.8)
        shader.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)
        if a < 1:
            shader.CreateInput("opacity", Sdf.ValueTypeNames.Float).Set(a)
        if texture:
            reader = UsdShade.Shader.Define(self.stage, material.GetPath().AppendChild("st"))
            reader.CreateIdAttr("UsdPrimvarReader_float2")
            reader.CreateInput("varname", Sdf.ValueTypeNames.Token).Set("st")
            image = UsdShade.Shader.Define(self.stage, material.GetPath().AppendChild("texture"))
            image.CreateIdAttr("UsdUVTexture")
            image.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(texture))
            image.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(
                reader.ConnectableAPI(), "result"
            )
            image.CreateInput("wrapS", Sdf.ValueTypeNames.Token).Set("clamp")
            image.CreateInput("wrapT", Sdf.ValueTypeNames.Token).Set("clamp")
            image.CreateOutput("rgb", Sdf.ValueTypeNames.Float3)
            shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
                image.ConnectableAPI(), "rgb"
            )
        else:
            shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(r, g, b))
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        self.made[key] = material
        return material


def _color(gprim: UsdGeom.Gprim, rgba: Iterable[float], materials: Materials | None, texture: str | None = None) -> None:
    r, g, b, a = (float(v) for v in rgba)
    gprim.CreateDisplayColorAttr([Gf.Vec3f(r, g, b)])
    if a < 1:
        gprim.CreateDisplayOpacityAttr([a])
    if materials is not None:
        UsdShade.MaterialBindingAPI.Apply(gprim.GetPrim()).Bind(materials.get(rgba, texture))


def _role(prim: Usd.Prim, role: str, convex: bool = False) -> None:
    """Collision per the shape's role (see the module's doc)."""
    if role in ("both", "collision"):
        UsdPhysics.CollisionAPI.Apply(prim)
        if convex:
            UsdPhysics.MeshCollisionAPI.Apply(prim).CreateApproximationAttr(UsdPhysics.Tokens.convexHull)
    if role == "collision":
        UsdGeom.Imageable(prim).CreatePurposeAttr(UsdGeom.Tokens.guide)
        prim.AddAppliedSchema("MjcCollisionAPI")
        prim.CreateAttribute("mjc:group", Sdf.ValueTypeNames.Int, custom=False, variability=Sdf.VariabilityUniform).Set(
            COLLISION_GROUP
        )


def _mesh(stage: Usd.Stage, path: Sdf.Path, vertices: list[float], faces: list[float]) -> UsdGeom.Mesh:
    mesh = UsdGeom.Mesh.Define(stage, path)
    # MuJoCo weighs every mesh; a flat one (a screen, a sign) has no volume, so each is weighed as a shell
    mesh.GetPrim().AddAppliedSchema("MjcMeshCollisionAPI")
    mesh.GetPrim().CreateAttribute("mjc:inertia", Sdf.ValueTypeNames.Token, custom=False, variability=Sdf.VariabilityUniform).Set("shell")
    points = np.asarray(vertices, dtype=np.float64).reshape(-1, 3)
    indices = np.asarray(faces, dtype=np.int64).reshape(-1)
    mesh.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(points.astype(np.float32)))
    mesh.CreateFaceVertexCountsAttr(Vt.IntArray.FromNumpy(np.full(len(indices) // 3, 3, dtype=np.int32)))
    mesh.CreateFaceVertexIndicesAttr(Vt.IntArray.FromNumpy(indices.astype(np.int32)))
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    if len(points):
        mesh.CreateExtentAttr([Gf.Vec3f(*points.min(axis=0)), Gf.Vec3f(*points.max(axis=0))])
    return mesh


# ---------------------------------------------------------------- mesh assets (library / cooked imports) as USD layers


def _read_obj(path: Path) -> tuple[np.ndarray, np.ndarray]:
    vertices: list[list[float]] = []
    faces: list[list[int]] = []
    for line in path.read_text().splitlines():
        if line.startswith("v "):
            vertices.append([float(v) for v in line.split()[1:4]])
        elif line.startswith("f "):
            ids = [int(token.split("/")[0]) for token in line.split()[1:]]
            ids = [i - 1 if i > 0 else len(vertices) + i for i in ids]
            for k in range(1, len(ids) - 1):
                faces.append([ids[0], ids[k], ids[k + 1]])
    return np.asarray(vertices, dtype=np.float64).reshape(-1, 3), np.asarray(faces, dtype=np.int64).reshape(-1, 3)


def asset_layer(asset: dict[str, Any], cache_dir: Path) -> Path:
    """A mesh asset (MeshAsset + its folder ``dir``) as a USD layer: /Asset/visual in a "lod" variant set (high,
    medium, low: levels.py), textured, and /Asset/<hull> per collision hull."""
    import levels

    folder = Path(asset["dir"])
    level_files = [(name, folder / levels.level_file(name)) for name in levels.LEVELS]
    level_files = [(name, path) for name, path in level_files if path.exists()]
    digest = hashlib.sha256()
    digest.update(WRITER.encode())
    digest.update(json.dumps({k: asset.get(k) for k in ("id", "visuals", "hulls")}, sort_keys=True).encode())
    for file in [path for _, path in level_files] + [folder / v["file"] for v in asset.get("visuals", [])] + [folder / h for h in asset.get("hulls", [])]:
        try:
            digest.update(file.read_bytes())
        except OSError:
            pass
    # a name of its own: an export copies every layer into one folder by its file name
    out = cache_dir / "assets" / f"{_name(asset['id'])}-{digest.hexdigest()[:12]}.usdc"
    if out.exists():
        return out
    textures = out.parent / f"{out.stem}_textures"

    def write(partial: Path) -> None:
        stage = Usd.Stage.CreateNew(str(partial))
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        root = UsdGeom.Xform.Define(stage, "/Asset")
        stage.SetDefaultPrim(root.GetPrim())
        visual = root.GetPath().AppendChild("visual")
        if level_files:
            variants = root.GetPrim().GetVariantSets().AddVariantSet("lod")
            for name, path in level_files:
                variants.AddVariant(name)
                variants.SetVariantSelection(name)
                with variants.GetVariantEditContext():
                    _textured_parts(stage, visual, levels.parts(path), textures, name, Materials(stage, root.GetPath()))
            variants.SetVariantSelection(level_files[0][0])
        else:
            materials = Materials(stage, root.GetPath())
            UsdGeom.Xform.Define(stage, visual)
            for item in asset.get("visuals", []):
                vertices, faces = _read_obj(folder / item["file"])
                mesh = _mesh(stage, visual.AppendChild(_name(Path(item["file"]).stem)), vertices.ravel().tolist(), faces.ravel().tolist())
                _color(mesh, item.get("rgba", [0.7, 0.7, 0.7, 1]), materials)
        for hull in asset.get("hulls", []):
            vertices, faces = _read_obj(folder / hull)
            mesh = _mesh(stage, root.GetPath().AppendChild(_name(Path(hull).stem)), vertices.ravel().tolist(), faces.ravel().tolist())
            _role(mesh.GetPrim(), "collision", convex=True)
        stage.GetRootLayer().Save()

    out.parent.mkdir(parents=True, exist_ok=True)
    _write_whole(out, write)
    return out


def _textured_parts(stage: Usd.Stage, path: Sdf.Path, parts: list[dict[str, Any]], textures: Path, level: str, materials: Materials) -> None:
    """A GLB's parts as meshes under path, each with its base color texture (a PNG beside the layer) or its color."""
    UsdGeom.Xform.Define(stage, path)
    for k, part in enumerate(parts):
        mesh = _mesh(stage, path.AppendChild(f"part_{k}"), part["vertices"].ravel().tolist(), part["faces"].ravel().tolist())
        texture = None
        if part["uv"] is not None and part["image"] is not None:
            textures.mkdir(parents=True, exist_ok=True)
            image = textures / f"part_{k}_{level}.png"
            part["image"].save(image)
            texture = f"./{textures.name}/{image.name}"
            st = np.asarray(part["uv"], dtype=np.float32)
            UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex).Set(Vt.Vec2fArray.FromNumpy(st))
        _color(mesh, part["rgba"], materials, texture)


# ---------------------------------------------------------------- writing a world


def _shape(stage: Usd.Stage, path: Sdf.Path, shape: dict[str, Any], materials: Materials, asset_layers: dict[str, Path], cache_dir: Path, models: set[str]) -> None:
    role = shape.get("role", "both")
    if role == "editor":
        return
    kind = shape["type"]
    size = [float(v) for v in shape.get("size", [])]
    rgba = shape.get("rgba", [0.7, 0.7, 0.7, 1])
    pos, quat = shape.get("pos", [0, 0, 0]), shape.get("quat", [0, 0, 0, 1])
    if kind == "hfield":
        holder = UsdGeom.Xform.Define(stage, path)
        _set_pose(holder, pos, quat)
        holder.GetPrim().GetReferences().AddReference(str(hfield_layer(shape, cache_dir)))
        return
    if kind == "mesh" and shape.get("meshFile"):
        file = shape["meshFile"]
        layer = asset_layers.get(file["asset"])
        if layer is None:
            return
        holder = UsdGeom.Xform.Define(stage, path)
        _set_pose(holder, pos, quat)
        holder.AddScaleOp().Set(Gf.Vec3f(*[float(v) for v in file.get("scale", [1, 1, 1])]))
        if file["asset"] in models:
            # a library model: its own default prim (look, lod variants, colliders), instanced
            holder.GetPrim().GetReferences().AddReference(str(layer))
            holder.GetPrim().SetInstanceable(True)
            return
        # the asset's look is one prim (its detail levels the "lod" variant set), each collision hull its own
        part = "visual" if role == "visual" else _name(Path(file["file"]).stem)
        holder.GetPrim().GetReferences().AddReference(str(layer), Sdf.Path("/Asset").AppendChild(part))
        return
    if kind == "box":
        gprim = UsdGeom.Cube.Define(stage, path)
        gprim.CreateSizeAttr(1.0)
        _set_pose(gprim, pos, quat)
        gprim.AddScaleOp().Set(Gf.Vec3f(*[2 * v for v in size[:3]]))
    elif kind == "cylinder":
        gprim = UsdGeom.Cylinder.Define(stage, path)
        gprim.CreateRadiusAttr(size[0])
        gprim.CreateHeightAttr(2 * size[1])
        gprim.CreateAxisAttr(UsdGeom.Tokens.z)
        _set_pose(gprim, pos, quat)
    elif kind == "sphere":
        gprim = UsdGeom.Sphere.Define(stage, path)
        gprim.CreateRadiusAttr(size[0])
        _set_pose(gprim, pos, quat)
    elif kind == "ellipsoid":
        gprim = UsdGeom.Sphere.Define(stage, path)
        gprim.CreateRadiusAttr(1.0)
        _set_pose(gprim, pos, quat)
        gprim.AddScaleOp().Set(Gf.Vec3f(*size[:3]))
    elif kind == "mesh" and shape.get("mesh"):
        # the mesh's arrays live in a file of their own (sim2 wants a skeleton: no geometry in the scene's layer)
        mesh = shape["mesh"]
        texture = shape.get("textureFile")
        gprim = UsdGeom.Mesh.Define(stage, path)
        gprim.GetPrim().GetReferences().AddReference(
            str(mesh_layer(mesh, cache_dir, with_texcoords=bool(texture)))
        )
        _set_pose(gprim, pos, quat)
        _role(gprim.GetPrim(), role, convex=True)
        _color(gprim, rgba, materials, texture if texture and mesh.get("texcoords") else None)
        return
    else:
        return
    _role(gprim.GetPrim(), role)
    _color(gprim, rgba, materials)


def _hfield(stage: Usd.Stage, path: Sdf.Path, shape: dict[str, Any], materials: Materials) -> None:
    """A height field: a visual grid mesh, and one convex prism per triangle to collide with."""
    h = shape["hfield"]
    nrow, ncol = int(h["nrow"]), int(h["ncol"])
    sx, sy, top, base = (float(v) for v in h["size"])
    heights = np.asarray(h["elevation"], dtype=np.float64).reshape(nrow, ncol) * top
    xs = np.linspace(-sx, sx, ncol)
    # the first row is +y (MuJoCo's order)
    ys = np.linspace(sy, -sy, nrow)
    UsdGeom.Xform.Define(stage, path)
    grid = np.stack(np.meshgrid(xs, ys), axis=-1)
    points = np.concatenate([grid, heights[..., None]], axis=-1).reshape(-1, 3)
    triangles = []
    for r in range(nrow - 1):
        for c in range(ncol - 1):
            a, b, d, e = r * ncol + c, r * ncol + c + 1, (r + 1) * ncol + c, (r + 1) * ncol + c + 1
            # rows run toward -y, so (a, d, b) winds counter-clockwise seen from above
            triangles.append((a, d, b))
            triangles.append((b, d, e))
    tri = np.asarray(triangles, dtype=np.int64)
    surface = _mesh(stage, path.AppendChild("surface"), points.ravel().tolist(), tri.ravel().tolist())
    _color(surface, shape.get("rgba", [0.5, 0.6, 0.4, 1]), materials)
    if shape.get("role", "both") not in ("both", "collision"):
        return
    collision = UsdGeom.Scope.Define(stage, path.AppendChild("collision"))
    collision.CreatePurposeAttr(UsdGeom.Tokens.guide)
    floor = float(points[:, 2].min()) - base
    # one prism per triangle of the samples the shape's collisionStep keeps (the noise's Nyquist rate)
    points, tri = _coarse_grid(heights, sx, sy, int(h.get("collisionStep", 1)))
    prism_faces = [0, 2, 1, 3, 4, 5, 0, 1, 4, 0, 4, 3, 1, 2, 5, 1, 5, 4, 2, 0, 3, 2, 3, 5]
    for k, (a, b, c) in enumerate(tri):
        corners = points[[a, b, c]]
        bottom = corners.copy()
        bottom[:, 2] = floor
        prism = _mesh(stage, collision.GetPath().AppendChild(f"p{k}"), np.concatenate([bottom, corners]).ravel().tolist(), prism_faces)
        _role(prism.GetPrim(), "collision", convex=True)


def mesh_layer(mesh: dict[str, Any], cache_dir: Path, with_texcoords: bool = False) -> Path:
    """An inline mesh (vertices, faces[, texcoords]) as a layer of its own (/Mesh), kept by its content."""
    key = {k: mesh.get(k) for k in ("vertices", "faces")}
    if with_texcoords:
        key["texcoords"] = mesh.get("texcoords")
    digest = hashlib.sha256((WRITER + json.dumps(key, sort_keys=True)).encode()).hexdigest()[:16]
    out = Path(cache_dir) / "meshes" / f"mesh-{digest}.usdc"
    if out.exists():
        return out

    def write(partial: Path) -> None:
        stage = Usd.Stage.CreateNew(str(partial))
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        made = _mesh(stage, Sdf.Path("/Mesh"), mesh["vertices"], mesh["faces"])
        if with_texcoords and mesh.get("texcoords"):
            st = np.asarray(mesh["texcoords"], dtype=np.float32).reshape(-1, 2).copy()
            # MuJoCo's v runs down the image, USD's up
            st[:, 1] = 1 - st[:, 1]
            primvar = UsdGeom.PrimvarsAPI(made).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex)
            primvar.Set(Vt.Vec2fArray.FromNumpy(st))
        stage.SetDefaultPrim(made.GetPrim())
        stage.GetRootLayer().Save()

    _write_whole(out, write)
    return out


def _spec_files(spec: Sdf.PrimSpec) -> set[str]:
    """The files one prim spec names (arcs, assetInfo identifier, asset attributes), as absolute paths."""
    named: list[str] = []
    for has_arcs, key in ((spec.hasReferences, "references"), (spec.hasPayloads, "payload")):
        if not has_arcs:
            continue
        stated = spec.GetInfo(key)
        for field in ("explicitItems", "addedItems", "prependedItems", "appendedItems"):
            named += [arc.assetPath for arc in getattr(stated, field) if arc.assetPath]
    identifier = spec.assetInfo.get("identifier") if spec.assetInfo else None
    if isinstance(identifier, Sdf.AssetPath) and identifier.path:
        named.append(identifier.path)
    for attribute in spec.attributes:
        if attribute.typeName not in (Sdf.ValueTypeNames.Asset, Sdf.ValueTypeNames.AssetArray):
            continue
        values = [attribute.default] + [
            spec.layer.QueryTimeSample(attribute.path, t) for t in spec.layer.ListTimeSamplesForPath(attribute.path)
        ]
        for value in values:
            if isinstance(value, Sdf.AssetPath) and value.path:
                named.append(value.path)
            elif isinstance(value, Sdf.AssetPathArray):
                named += [a.path for a in value if a.path]
    return {
        os.path.normpath(str(spec.layer.ComputeAbsolutePath(asset)))
        for asset in named
        if "://" not in asset
    }


def stamp_versions(root_file: Path) -> int:
    """Declare each file-naming prim's files' sha256 in its assetInfo version (sim2 refuses a scene without)."""
    stage = Usd.Stage.Open(str(root_file))
    root = stage.GetRootLayer()
    named: dict[str, set[str]] = {}
    for prim in stage.Traverse(Usd.TraverseInstanceProxies(Usd.PrimAllPrimsPredicate)):
        for spec in prim.GetPrimStack():
            files = _spec_files(spec)
            if files:
                named.setdefault(str(prim.GetPath()), set()).update(files)
    hashes: dict[str, str] = {}
    stamped = 0
    for path, files in sorted(named.items()):
        digests = []
        for file in sorted(files):
            if file not in hashes:
                try:
                    hashes[file] = hashlib.sha256(Path(file).read_bytes()).hexdigest()
                except OSError:
                    hashes[file] = ""
            digests.append(hashes[file])
        if not all(digests):
            continue
        spec = root.GetPrimAtPath(path) or Sdf.CreatePrimInLayer(root, path)
        spec.assetInfo["version"] = "sha256:" + ":".join(digests)
        stamped += 1
    root.Save()
    return stamped


def hfield_layer(shape: dict[str, Any], cache_dir: Path) -> Path:
    """A height field as a layer of its own (/Hill), kept by its content so its prisms are written once."""
    key = {k: shape.get(k) for k in ("hfield", "rgba", "role")}
    digest = hashlib.sha256((WRITER + json.dumps(key, sort_keys=True)).encode()).hexdigest()[:16]
    out = Path(cache_dir) / "hills" / f"hill-{digest}.usdc"
    if out.exists():
        return out

    def write(partial: Path) -> None:
        stage = Usd.Stage.CreateNew(str(partial))
        UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
        UsdGeom.SetStageMetersPerUnit(stage, 1.0)
        root = Sdf.Path("/Hill")
        _hfield(stage, root, shape, Materials(stage, root))
        stage.SetDefaultPrim(stage.GetPrimAtPath(root))
        stage.GetRootLayer().Save()

    _write_whole(out, write)
    return out


def _coarse_grid(heights: np.ndarray, sx: float, sy: float, step: int) -> tuple[np.ndarray, np.ndarray]:
    """Every step-th sample of the height field (and its last row and column), as points and triangles."""
    nrow, ncol = heights.shape
    rows = sorted(set(range(0, nrow, max(1, step))) | {nrow - 1})
    cols = sorted(set(range(0, ncol, max(1, step))) | {ncol - 1})
    xs = np.linspace(-sx, sx, ncol)[cols]
    ys = np.linspace(sy, -sy, nrow)[rows]
    grid = np.stack(np.meshgrid(xs, ys), axis=-1)
    points = np.concatenate([grid, heights[np.ix_(rows, cols)][..., None]], axis=-1).reshape(-1, 3)
    width = len(cols)
    triangles = []
    for r in range(len(rows) - 1):
        for c in range(width - 1):
            a, b, d, e = r * width + c, r * width + c + 1, (r + 1) * width + c, (r + 1) * width + c + 1
            triangles.append((a, d, b))
            triangles.append((b, d, e))
    return points, np.asarray(triangles, dtype=np.int64)


def _light(stage: Usd.Stage, path: Sdf.Path, light: dict[str, Any]) -> None:
    rgb = [float(v) for v in light.get("rgb", [1, 1, 1])]
    strength = max(rgb) or 1.0
    color = Gf.Vec3f(*[v / strength for v in rgb])
    # the item's brightness as the light's intensity, its color as the color; its reach (USD has none) in customData
    if light.get("type") == "sun":
        usd_light = UsdLux.DistantLight.Define(stage, path)
    else:
        usd_light = UsdLux.SphereLight.Define(stage, path)
        if light.get("type") == "spot":
            UsdLux.ShapingAPI.Apply(usd_light.GetPrim()).CreateShapingConeAngleAttr(float(light.get("angle", 45)))
    usd_light.CreateIntensityAttr(strength)
    usd_light.CreateColorAttr(color)
    UsdLux.ShadowAPI.Apply(usd_light.GetPrim()).CreateShadowEnableAttr(bool(light.get("shadows", True)))
    _custom(usd_light.GetPrim(), "light", light)


def _camera(stage: Usd.Stage, path: Sdf.Path, view: dict[str, Any]) -> None:
    eye = Gf.Vec3d(*[float(v) for v in view["eye"]])
    target = Gf.Vec3d(*[float(v) for v in view["target"]])
    back = eye - target
    back = back.GetNormalized() if back.GetLength() > 1e-9 else Gf.Vec3d(0, -1, 0)
    up = Gf.Vec3d(0, 0, 1)
    right = Gf.Cross(up, back)
    if right.GetLength() < 1e-9:
        right = Gf.Vec3d(1, 0, 0)
    right = right.GetNormalized()
    true_up = Gf.Cross(back, right)
    m = Gf.Matrix4d(
        right[0], right[1], right[2], 0,
        true_up[0], true_up[1], true_up[2], 0,
        back[0], back[1], back[2], 0,
        eye[0], eye[1], eye[2], 1,
    )
    camera = UsdGeom.Camera.Define(stage, path)
    camera.AddTransformOp().Set(m)
    fov = math.radians(float(view.get("fov", 50)))
    # the focal length that gives the view's vertical field of view on USD's default film back
    camera.CreateFocalLengthAttr(camera.GetVerticalApertureAttr().Get() / 2 / math.tan(fov / 2))
    _custom(camera.GetPrim(), "view", view)


def _spawn(stage: Usd.Stage, path: Sdf.Path, spawn: dict[str, Any]) -> None:
    xform = UsdGeom.Xform.Define(stage, path)
    if "quat" in spawn:
        _set_pose(xform, spawn["pos"], spawn["quat"])
    else:
        yaw = float(spawn.get("yaw", 0))
        _set_pose(xform, spawn["pos"], [0, 0, math.sin(yaw / 2), math.cos(yaw / 2)])
    xform.GetPrim().AddAppliedSchema(SPAWN_API)
    volume = spawn.get("volume") or {}
    size = [float(v) for v in volume.get("size", [1, 1, 2])]
    offset = [float(v) for v in volume.get("offset", [0, 0, size[2] / 2])]
    cube = UsdGeom.Cube.Define(stage, path.AppendChild("volume"))
    cube.CreateSizeAttr(1.0)
    cube.CreatePurposeAttr(UsdGeom.Tokens.guide)
    cube.AddTranslateOp(UsdGeom.XformOp.PrecisionDouble).Set(Gf.Vec3d(*offset))
    cube.AddScaleOp().Set(Gf.Vec3f(*size))
    if spawn.get("data") is not None:
        _custom(xform.GetPrim(), "spawn", spawn["data"])


def write_scene(desc: dict[str, Any], out: Path, cache_dir: Path) -> dict[str, Any]:
    """Write a world description (src/world/usd.ts) as a USD scene at ``out``; mesh assets become layers in cache_dir."""
    out = Path(out)
    # an asset that is a USD model already (the model library) is referenced as it is; the rest get a layer made
    asset_layers = {
        asset_id: Path(asset["usd"]) if asset.get("usd") else asset_layer(asset, cache_dir)
        for asset_id, asset in desc.get("assets", {}).items()
    }

    def write(partial: Path) -> None:
        stage = Usd.Stage.CreateNew(str(partial))
        _author_world(stage, desc, asset_layers, Path(cache_dir))
        stage.GetRootLayer().Save()

    _write_whole(out, write)
    return {"path": str(out)}


def _author_world(stage: Usd.Stage, desc: dict[str, Any], asset_layers: dict[str, Path], cache_dir: Path) -> None:
    models = {asset_id for asset_id, asset in desc.get("assets", {}).items() if asset.get("usd")}
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    UsdPhysics.SetStageKilogramsPerUnit(stage, 1.0)
    root_name = _name(desc.get("root") or "world", "world")
    root = UsdGeom.Xform.Define(stage, f"/{root_name}")
    stage.SetDefaultPrim(root.GetPrim())
    Usd.ModelAPI(root.GetPrim()).SetKind("assembly")
    layer = stage.GetRootLayer()
    layer.customLayerData = {
        WB: json.dumps({"format": FORMAT, "project": desc.get("project", {})}, separators=(",", ":")),
        "creator": "dim-world-builder",
    }
    materials = Materials(stage, root.GetPath())

    scene = UsdPhysics.Scene.Define(stage, "/PhysicsScene")
    scene.CreateGravityDirectionAttr(Gf.Vec3f(0, 0, -1))
    scene.CreateGravityMagnitudeAttr(9.81)
    physics = UsdShade.Material.Define(stage, root.GetPath().AppendPath(Sdf.Path("Physics/PhysicsMaterial")))
    physics_api = UsdPhysics.MaterialAPI.Apply(physics.GetPrim())
    physics_api.CreateStaticFrictionAttr(1.0)
    physics_api.CreateDynamicFrictionAttr(1.0)
    physics_api.CreateRestitutionAttr(0.0)
    UsdShade.MaterialBindingAPI.Apply(root.GetPrim()).Bind(
        physics, UsdShade.Tokens.weakerThanDescendants, "physics"
    )

    geometry = root.GetPath().AppendChild("Geometry")
    UsdGeom.Scope.Define(stage, geometry)
    taken: set[str] = set()
    for body in desc.get("bodies", []):
        name = _name(body["name"], "body")
        while name in taken:
            name = f"{name}_"
        taken.add(name)
        path = geometry.AppendChild(name)
        xform = UsdGeom.Xform.Define(stage, path)
        _set_pose(xform, body["pos"], body.get("quat"))
        prim = xform.GetPrim()
        if body.get("item") is not None:
            _custom(prim, "item", body["item"])
        if body.get("generated"):
            _custom(prim, "generated", body["generated"])
        if body.get("mover"):
            rigid = UsdPhysics.RigidBodyAPI.Apply(prim)
            rigid.CreateKinematicEnabledAttr(True)
            weld = UsdPhysics.FixedJoint.Define(stage, path.AppendChild("weld"))
            weld.CreateBody1Rel().SetTargets([path])
            _custom(prim, "mover", body["mover"])
        shape_names: set[str] = set()
        for index, shape in enumerate(body.get("shapes", [])):
            shape_name = f"s{index}"
            if shape.get("meshFile"):
                shape_name = _name(Path(shape["meshFile"]["file"]).stem)
            while shape_name in shape_names:
                shape_name = f"{shape_name}_"
            shape_names.add(shape_name)
            _shape(stage, path.AppendChild(shape_name), shape, materials, asset_layers, cache_dir, models)
        for index, light in enumerate(body.get("lights") or []):
            _light(stage, path.AppendChild(f"light{index}" if index else "light"), light)

    if desc.get("spawns"):
        spawns = root.GetPath().AppendChild("spawns")
        UsdGeom.Scope.Define(stage, spawns)
        for spawn in desc["spawns"]:
            _spawn(stage, spawns.AppendChild(_name(spawn["name"], "spawn")), spawn)

    if desc.get("views"):
        views = root.GetPath().AppendChild("Views")
        UsdGeom.Scope.Define(stage, views)
        for view in desc["views"]:
            _camera(stage, views.AppendChild(_name(view["key"], "view")), view)

    for imported in desc.get("imports", []):
        _author_import(stage, root.GetPath(), imported)

    # roads and sidewalks (project.splines): their meshes per detail level and their ground's collision, generated
    splines = (desc.get("project") or {}).get("splines")
    if splines and splines.get("paths"):
        from spline_builder.usd_author import author as author_splines

        author_splines(stage, root.GetPath().AppendChild("splines"), splines)


def _author_import(stage: Usd.Stage, root: Sdf.Path, imported: dict[str, Any]) -> None:
    """An imported file under the world, referenced; each item prim's move is an override, each removed prim inactive."""
    path = root.AppendChild(_name(imported["name"], "imported"))
    holder = UsdGeom.Xform.Define(stage, path)
    correction = _matrix(imported["correction"]) if imported.get("correction") else Gf.Matrix4d(1.0)
    if correction != Gf.Matrix4d(1.0):
        holder.AddTransformOp().Set(correction)
    holder.GetPrim().GetReferences().AddReference(imported["file"])
    # moves "outer": each item's move is an op of its own outside the file's pose (older files baked the whole pose)
    _custom(holder.GetPrim(), "import", {**{k: imported.get(k) for k in ("id", "name", "correction", "hidden", "prims")}, "moves": "outer"})
    source = Usd.Stage.Open(imported["file"], Usd.Stage.LoadAll)
    source_root = source.GetDefaultPrim() or next(iter(source.GetPseudoRoot().GetChildren()), None)
    kept = {item["prim"]: item for item in imported.get("items", [])}
    for relative in imported.get("hidden", []) + [p for p in imported.get("prims", []) if p not in kept]:
        target = stage.OverridePrim(path.AppendPath(Sdf.Path(relative)))
        target.SetActive(False)
    for relative, item in kept.items():
        target_path = path.AppendPath(Sdf.Path(relative))
        target = stage.GetPrimAtPath(target_path)
        if not target:
            continue
        _custom(target, "usd_item", item["item"])
        source_prim = source.GetPrimAtPath(source_root.GetPath().AppendPath(Sdf.Path(relative)))
        if not source_prim:
            continue
        cache = UsdGeom.XformCache()
        original = cache.GetLocalToWorldTransform(source_prim) * correction
        params = item["item"].get("params", {})
        origin = params.get("origin", {})
        m_origin = _rigid(origin.get("position", [0, 0, 0]), origin.get("rotation", [0, 0, 0, 1]))
        m_item = _scale(item.get("scale", [1, 1, 1])) * _rigid(item["pos"], item["quat"])
        delta = m_origin.GetInverse() * m_item
        if _close(original * delta, original):
            continue
        xformable = UsdGeom.Xformable(target)
        if not xformable:
            continue
        # the move as an op outside the prim's own ones (first in order), so a later change to the file's own pose
        # still shows: a baked whole pose kept every prim where the file had it when this was written
        parent_world = UsdGeom.XformCache().GetParentToWorldTransform(source_prim) * correction
        own = xformable.GetOrderedXformOps()
        op = xformable.AddTransformOp(opSuffix=WB)
        op.Set(parent_world * delta * parent_world.GetInverse())
        xformable.SetXformOpOrder([op, *own], xformable.GetResetXformStack())


def _close(a: Gf.Matrix4d, b: Gf.Matrix4d, tolerance: float = 1e-6) -> bool:
    return all(abs(a[i][j] - b[i][j]) <= tolerance for i in range(4) for j in range(4))


# ---------------------------------------------------------------- reading any USD


def _stage_correction(stage: Usd.Stage) -> Gf.Matrix4d:
    """What turns the stage's frame into World Builder's (Z up, meters)."""
    m = _scale([UsdGeom.GetStageMetersPerUnit(stage)] * 3)
    if UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.y:
        # Y up -> Z up: a quarter turn about +x
        m = m * Gf.Matrix4d(1.0).SetRotate(Gf.Rotation(Gf.Vec3d(1, 0, 0), 90))
    return m


def _has_geometry(prim: Usd.Prim) -> bool:
    for child in Usd.PrimRange(prim, Usd.TraverseInstanceProxies()):
        if child.IsA(UsdGeom.Gprim) or child.IsA(UsdGeom.PointInstancer):
            return True
    return False


def _is_container(prim: Usd.Prim) -> bool:
    """A grouping prim to look inside rather than take whole: a Scope, or an untyped/Xform prim that only groups."""
    if prim.IsA(UsdGeom.Scope) or not prim.GetTypeName():
        return True
    return False


def candidates(root: Usd.Prim) -> Iterator[Usd.Prim]:
    """The prims of a scene that become items: the default prim's children with geometry, looking inside groups."""
    for child in root.GetChildren():
        if not child.IsActive():
            continue
        if _read_custom(child, "item") is not None or _read_custom(child, "import") is not None:
            yield child
            continue
        if _read_custom(child, "generated") is not None or _applies(child, SPAWN_API):
            yield child
            continue
        if child.IsA(UsdGeom.Camera) or child.IsA(UsdShade.Material) or child.IsA(UsdPhysics.Scene):
            continue
        if _is_container(child):
            yield from candidates(child)
            continue
        if _has_geometry(child):
            yield child


def _bounds(prim: Usd.Prim, frame: Gf.Matrix4d) -> tuple[list[float], list[float]] | None:
    """The prim's renderable bounds in a frame (``frame`` maps world to it)."""
    cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render], useExtentsHint=True)
    box = cache.ComputeWorldBound(prim)
    if box.GetRange().IsEmpty():
        return None
    aligned = Gf.BBox3d(box.GetRange(), box.GetMatrix() * frame).ComputeAlignedRange()
    return [float(v) for v in aligned.GetMin()], [float(v) for v in aligned.GetMax()]


def inspect(path: str) -> dict[str, Any]:
    """A USD file sorted into World Builder's project data, items, spawn points, views, imports and other prims."""
    stage = Usd.Stage.Open(str(path), Usd.Stage.LoadAll)
    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if root is None:
        raise ValueError(f"{path} has no prims")
    correction = _stage_correction(stage)
    raw = stage.GetRootLayer().customLayerData.get(WB)
    project = None
    if raw:
        try:
            project = json.loads(raw).get("project")
        except (TypeError, ValueError):
            project = None
    cache = UsdGeom.XformCache()
    elevations = {f.get("id"): float(f.get("elevation", 0)) for f in (project or {}).get("floors", [])}
    out: dict[str, Any] = {
        "root": root.GetName(),
        "project": project,
        "items": [],
        "spawns": [],
        "views": [],
        "imports": [],
        "others": [],
        "taken": [],
    }
    root_path = root.GetPath()

    def relative(prim: Usd.Prim) -> str:
        return str(prim.GetPath().MakeRelativePath(root_path))

    for prim in candidates(root):
        world = cache.GetLocalToWorldTransform(prim) * correction
        position, rotation, scale = _decompose(world)
        item = _read_custom(prim, "item")
        if item is not None:
            out["items"].append({"item": item, "position": position, "rotation": rotation, "prim": relative(prim)})
            out["taken"].append(relative(prim))
            continue
        if _read_custom(prim, "generated") is not None:
            out["taken"].append(relative(prim))
            continue
        if _applies(prim, SPAWN_API):
            out["spawns"].append(_read_spawn(prim, world, cache))
            out["taken"].append(relative(prim))
            continue
        imported = _read_custom(prim, "import")
        if imported is not None:
            out["imports"].append(_read_import(prim, imported, correction, cache, elevations))
            out["taken"].append(relative(prim))
            continue
        out["others"].append(relative(prim))
    # spawn points not under a candidate (a spawns Scope is a container, so they were met above), views anywhere
    for prim in Usd.PrimRange(root):
        if prim.IsA(UsdGeom.Camera):
            view = _read_custom(prim, "view")
            if view is not None:
                out["views"].append(view)
                out["taken"].append(relative(prim))
    return out


def _read_spawn(prim: Usd.Prim, world: Gf.Matrix4d, cache: UsdGeom.XformCache) -> dict[str, Any]:
    position, rotation, _ = _decompose(world)
    x, y, z, w = rotation
    yaw = math.atan2(2 * (w * z + x * y), 1 - 2 * (y * y + z * z))
    volume = None
    for child in prim.GetChildren():
        if child.IsA(UsdGeom.Gprim) and UsdGeom.Imageable(child).ComputePurpose() == UsdGeom.Tokens.guide:
            cache_box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.guide])
            box = cache_box.ComputeRelativeBound(child, prim).ComputeAlignedRange()
            low, high = box.GetMin(), box.GetMax()
            volume = {
                "size": [float(high[i] - low[i]) for i in range(3)],
                "offset": [float((high[i] + low[i]) / 2) for i in range(3)],
            }
            break
    return {
        "name": prim.GetName(),
        "position": position,
        "yaw": yaw,
        "rotation": rotation,
        "volume": volume,
        "data": _read_custom(prim, "spawn"),
    }


def _reference_file(prim: Usd.Prim) -> str | None:
    for spec in prim.GetPrimStack():
        references = spec.referenceList
        for reference in list(references.prependedItems) + list(references.explicitItems) + list(references.appendedItems):
            if reference.assetPath:
                return spec.layer.ComputeAbsolutePath(reference.assetPath)
    return None


def _read_import(prim: Usd.Prim, imported: dict[str, Any], correction: Gf.Matrix4d, cache: UsdGeom.XformCache,
                 elevations: dict[str, float] | None = None) -> dict[str, Any]:
    """An import of a World Builder scene: its file, and each of its prims kept as an item with its pose now."""
    elevations = elevations or {}
    file = _reference_file(prim)
    source = Usd.Stage.Open(file, Usd.Stage.LoadAll) if file else None
    source_root = (source.GetDefaultPrim() or next(iter(source.GetPseudoRoot().GetChildren()), None)) if source else None
    # the import's own correction (its stage -> Z up, meters), then the scene's
    own = _matrix(imported["correction"]) if imported.get("correction") else Gf.Matrix4d(1.0)
    own = own * correction
    items = []
    for child in Usd.PrimRange(prim):
        if child == prim:
            continue
        item = _read_custom(child, "usd_item")
        if item is None:
            continue
        world = cache.GetLocalToWorldTransform(child) * correction
        relative = str(child.GetPath().MakeRelativePath(prim.GetPath()))
        if imported.get("moves") != "outer" and item.get("position") is not None:
            # a baked whole pose is where the file had the prim when it was written: the item's own record is the move
            p_ = item["position"]
            stored = _scale(item.get("scale", [1, 1, 1])) * _rigid([p_[0], p_[1], p_[2] + elevations.get(item.get("floor"), 0)], item.get("rotation", [0, 0, 0, 1]))
        else:
            stored = None
        items.append({"item": item, "prim": relative, **_usd_item_pose(item, world, source, source_root, relative, own, stored)})
    imported = {k: v for k, v in imported.items() if k != "moves"}
    return {**imported, "file": file, "items": items, "stamp": source_stamp(file) if file else None}


def _usd_item_pose(item: dict[str, Any], world: Gf.Matrix4d, source: Usd.Stage | None, source_root: Usd.Prim | None, relative: str, own: Gf.Matrix4d,
                   stored: Gf.Matrix4d | None = None) -> dict[str, Any]:
    """An imported prim's item pose, on its origin as the file has it now (moved = original * origin^-1 * scale * item),
    and that origin. stored: the item's own recorded pose, its move taken from that (over its recorded origin) instead
    of from the scene's (a file that baked whole poses)."""
    params = item.get("params", {})
    origin = params.get("origin", {})
    m_origin = _rigid(origin.get("position", [0, 0, 0]), origin.get("rotation", [0, 0, 0, 1]))
    original = None
    if source is not None and source_root is not None:
        found = source.GetPrimAtPath(source_root.GetPath().AppendPath(Sdf.Path(relative)))
        if found:
            original = UsdGeom.XformCache().GetLocalToWorldTransform(found) * own
    if original is None:
        return {"position": item.get("position"), "rotation": item.get("rotation"), "scale": item.get("scale")}
    delta = m_origin.GetInverse() * stored if stored is not None else original.GetInverse() * world
    now_position, now_rotation, _ = _decompose(original)
    position, rotation, scale = _decompose(_rigid(now_position, now_rotation) * delta)
    return {"position": position, "rotation": rotation, "scale": scale, "origin": {"position": now_position, "rotation": now_rotation}}


def _flat(m: Gf.Matrix4d) -> list[float]:
    return [float(m[i][j]) for i in range(4) for j in range(4)]


def _matrix(values: Iterable[float]) -> Gf.Matrix4d:
    v = [float(x) for x in values]
    return Gf.Matrix4d(*v)


# ---------------------------------------------------------------- imports: a copy of a USD file, its item prims, a GLB to draw them


def localize(source: str, out_dir: Path) -> Path:
    """Copy a USD file and everything it depends on into out_dir, paths made relative; returns the new root file."""
    out_dir = Path(out_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    if Path(source).suffix.lower() == ".usdz":
        target = out_dir / Path(source).name
        shutil.copyfile(source, target)
        return target
    UsdUtils.LocalizeAsset(str(source), str(out_dir))
    found = out_dir / Path(source).name
    if not found.exists():
        candidates_found = sorted(out_dir.glob("*.usd*"))
        if not candidates_found:
            raise RuntimeError(f"localizing {source} wrote no USD file into {out_dir}")
        found = candidates_found[0]
    return found


def coarsest(stage: Usd.Stage, root: Usd.Prim) -> None:
    """Every "lod" variant set under root on its coarsest level (the last listed of low/medium/high), in the session layer:
    what the editor draws an imported scene with (its file keeps its own choice)."""
    order = ["low", "medium", "high"]
    with Usd.EditContext(stage, stage.GetSessionLayer()):
        for prim in Usd.PrimRange(root):
            sets = prim.GetVariantSets()
            if not sets.HasVariantSet("lod"):
                continue
            lod = sets.GetVariantSet("lod")
            known = [name for name in order if name in lod.GetVariantNames()]
            if known:
                lod.SetVariantSelection(known[0])


def prepare_import(source: str, out_dir: Path, hidden: Iterable[str] = (), copy: bool = True) -> dict[str, Any]:
    """A self-contained copy of ``source`` in out_dir, with display.glb (one node per prim) and meta.json."""
    out_dir = Path(out_dir)
    hidden = set(hidden)
    root_file = localize(source, out_dir / "usd") if copy else Path(source)
    stage = Usd.Stage.Open(str(root_file), Usd.Stage.LoadAll)
    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if root is None:
        raise ValueError(f"{source} has no prims")
    coarsest(stage, root)
    correction = _stage_correction(stage)
    cache = UsdGeom.XformCache()
    prims = []
    meshes: list[tuple[str, list[dict[str, Any]]]] = []
    for prim in candidates(root):
        rel = str(prim.GetPath().MakeRelativePath(root.GetPath()))
        if rel in hidden or _applies(prim, SPAWN_API) or _read_custom(prim, "generated") is not None:
            continue
        if _read_custom(prim, "item") is not None or _read_custom(prim, "import") is not None:
            continue
        world = cache.GetLocalToWorldTransform(prim) * correction
        position, rotation, _ = _decompose(world)
        origin = _rigid(position, rotation)
        to_item = origin.GetInverse()
        parts = list(_triangles(prim, correction, to_item))
        if not parts:
            continue
        node = f"p{len(prims)}"
        low = np.min([p["vertices"].min(axis=0) for p in parts], axis=0)
        high = np.max([p["vertices"].max(axis=0) for p in parts], axis=0)
        prims.append({
            "prim": rel,
            "name": prim.GetName(),
            "node": node,
            "origin": {"position": position, "rotation": rotation},
            "size": [float(v) for v in high - low],
            "center": [float(v) for v in (high + low) / 2],
        })
        meshes.append((node, parts))
    _write_display_glb(out_dir / "display.glb", meshes)
    # made on demand (import_colliders) from this meta, so one made from an earlier one goes
    (out_dir / "collision.glb").unlink(missing_ok=True)
    meta = {
        "file": str(root_file),
        "name": _name(root.GetName(), "imported"),
        "source": str(source),
        "correction": _flat(correction),
        "hidden": sorted(hidden),
        "prims": prims,
        "stamp": source_stamp(str(root_file)),
    }
    (out_dir / "meta.json").write_text(json.dumps(meta))
    return meta


def _colliders(prim: Usd.Prim, correction: Gf.Matrix4d, to_item: Gf.Matrix4d) -> Iterator[dict[str, Any]]:
    """Every collider under prim as the sim's MuJoCo collides with it (a mesh as its convex hull, a primitive as is), in
    the item's frame, drawn or not (guide purpose, invisible, see-through)."""
    import trimesh

    cache = UsdGeom.XformCache()
    for child in Usd.PrimRange(prim, Usd.TraverseInstanceProxies()):
        if not child.HasAPI(UsdPhysics.CollisionAPI) or not child.IsA(UsdGeom.Gprim):
            continue
        if UsdPhysics.CollisionAPI(child).GetCollisionEnabledAttr().Get() is False:
            continue
        made = _tessellate(child)
        if made is None:
            continue
        if child.IsA(UsdGeom.Mesh):
            try:
                hull = trimesh.Trimesh(made["vertices"], made["faces"], process=False).convex_hull
                made = {"vertices": np.asarray(hull.vertices, dtype=np.float64), "faces": np.asarray(hull.faces, dtype=np.int64)}
            except Exception:  # noqa: BLE001  (a flat or degenerate mesh has no hull: drawn as it is)
                pass
        world = cache.GetLocalToWorldTransform(child) * correction * to_item
        yield {"vertices": _transform(made["vertices"], world), "faces": made["faces"], "rgba": (1.0, 1.0, 1.0, 1.0), "texture": None}


def import_colliders(out_dir: Path) -> dict[str, Any]:
    """collision.glb beside an import's display.glb: under each prim's node (the same name), its colliders merged."""
    out_dir = Path(out_dir)
    meta = json.loads((out_dir / "meta.json").read_text())
    stage = Usd.Stage.Open(meta["file"], Usd.Stage.LoadAll)
    root = stage.GetDefaultPrim() or next(iter(stage.GetPseudoRoot().GetChildren()), None)
    if root is None:
        raise ValueError(f"{meta['file']} has no prims")
    coarsest(stage, root)
    correction = _stage_correction(stage)
    nodes: list[tuple[str, list[dict[str, Any]]]] = []
    count = 0
    for entry in meta["prims"]:
        prim = stage.GetPrimAtPath(root.GetPath().AppendPath(entry["prim"]))
        if not prim:
            continue
        to_item = _rigid(entry["origin"]["position"], entry["origin"]["rotation"]).GetInverse()
        parts = list(_colliders(prim, correction, to_item))
        if parts:
            nodes.append((entry["node"], parts))
            count += len(parts)
    _write_display_glb(out_dir / "collision.glb", nodes)
    return {"prims": len(nodes), "colliders": count}


def source_stamp(path: str) -> str:
    """Changes when any layer the file brings in (sublayers, references, payloads, every variant's) changes on disk, or
    this writer does."""
    seen: dict[str, float] = {}
    pending = [path]
    while pending:
        layer = Sdf.Layer.FindOrOpen(pending.pop())
        if layer is None or not layer.realPath or layer.realPath in seen:
            continue
        seen[layer.realPath] = os.path.getmtime(layer.realPath)
        for asset in layer.GetCompositionAssetDependencies():
            resolved = layer.ComputeAbsolutePath(asset)
            if resolved and resolved.lower().endswith((".usd", ".usda", ".usdc")):
                pending.append(resolved)
    return hashlib.sha1((WRITER + json.dumps(sorted(seen.items()))).encode()).hexdigest()


def _tint(prim: Usd.Prim, shader_input: UsdShade.Input | None) -> list[float] | None:
    """A shader input's color for this gprim: the primvar its UsdPrimvarReader reads (else that reader's fallback), or its value."""
    for attribute in shader_input.GetValueProducingAttributes() if shader_input else []:
        source = attribute.GetPrim()
        node = UsdShade.Shader(source) if source.IsA(UsdShade.Shader) else None
        value = None
        if node and str(node.GetIdAttr().Get()).startswith("UsdPrimvarReader"):
            name = node.GetInput("varname").Get() if node.GetInput("varname") else None
            value = _primvar_value(prim, str(name)) if name else None
            if value is None and node.GetInput("fallback"):
                value = node.GetInput("fallback").Get()
        elif not isinstance(attribute.Get(), Sdf.AssetPath):
            value = attribute.Get()
        if value is None:
            continue
        first = value[0] if len(value) and hasattr(value[0], "__len__") else value
        return [float(v) for v in first][:3]
    return None


def _primvar_value(prim: Usd.Prim, name: str) -> Any:
    """A primvar's value on the gprim or the nearest ancestor that has it (primvars inherit down), else None."""
    primvar = UsdGeom.PrimvarsAPI(prim).FindPrimvarWithInheritance(name)
    if not primvar or not primvar.HasValue():
        return None
    value = primvar.ComputeFlattened()
    return value if value is not None else primvar.Get()


def _look(prim: Usd.Prim) -> tuple[tuple[float, float, float, float], str | None, str]:
    """The color a gprim shows (its material's diffuse: a constant, a primvar it reads, or a texture's fallback; else its
    displayColor), the texture file it shows if any, and the primvar holding that texture's uv."""
    rgb: list[float] | None = None
    texture: str | None = None
    uv_name = "st"
    alpha = 1.0
    material, _ = UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()
    shader = material.ComputeSurfaceSource()[0] if material else None
    color = (shader.GetInput("diffuseColor") or shader.GetInput("base_color")) if shader else None
    for attribute in color.GetValueProducingAttributes() if color else []:
        source = attribute.GetPrim()
        node = UsdShade.Shader(source) if source.IsA(UsdShade.Shader) else None
        kind = node.GetIdAttr().Get() if node else None
        if kind and str(kind).startswith("UsdPrimvarReader"):
            name = node.GetInput("varname").Get() if node.GetInput("varname") else None
            value = _primvar_value(prim, str(name)) if name else None
            if value is None and node.GetInput("fallback"):
                value = node.GetInput("fallback").Get()
            if value is not None and len(value):
                first = value[0] if hasattr(value[0], "__len__") else value
                rgb = [float(v) for v in first][:3]
            break
        if kind == "UsdUVTexture":
            file = node.GetInput("file").Get() if node.GetInput("file") else None
            texture = (file.resolvedPath or None) if isinstance(file, Sdf.AssetPath) else None
            st = node.GetInput("st")
            for reader in st.GetValueProducingAttributes() if st else []:
                reader_node = UsdShade.Shader(reader.GetPrim())
                if reader_node and reader_node.GetInput("varname"):
                    uv_name = str(reader_node.GetInput("varname").Get())
            # the texture's color times its scale (a tint, often a primvar each instance sets)
            rgb = _tint(prim, node.GetInput("scale")) or [1.0, 1.0, 1.0]
            break
        value = attribute.Get()
        if value is not None and not isinstance(value, Sdf.AssetPath):
            try:
                rgb = [float(v) for v in value][:3]
            except TypeError:
                rgb = None
            break
    opacity = shader.GetInput("opacity") if shader else None
    for attribute in opacity.GetValueProducingAttributes() if opacity else []:
        value = attribute.Get()
        if isinstance(value, (int, float)):
            alpha = float(value)
            break
    gprim = UsdGeom.Gprim(prim)
    if rgb is None:
        colors = gprim.GetDisplayColorPrimvar().ComputeFlattened() if gprim else None
        rgb = [float(v) for v in colors[0]] if colors else [0.7, 0.7, 0.7]
    shown = gprim.GetDisplayOpacityPrimvar().ComputeFlattened() if gprim else None
    if shown:
        alpha = min(alpha, float(max(shown)))
    return (rgb[0], rgb[1], rgb[2], alpha), texture, uv_name


def _triangles(prim: Usd.Prim, correction: Gf.Matrix4d, to_item: Gf.Matrix4d) -> Iterator[dict[str, Any]]:
    """Every renderable gprim under prim: vertices in the item's frame, triangles, rgba, and a texture with its uv."""
    cache = UsdGeom.XformCache()
    for child in Usd.PrimRange(prim, Usd.TraverseInstanceProxies()):
        imageable = UsdGeom.Imageable(child)
        if not imageable:
            continue
        if imageable.ComputeVisibility() == UsdGeom.Tokens.invisible:
            continue
        if imageable.ComputePurpose() in (UsdGeom.Tokens.guide, UsdGeom.Tokens.proxy):
            continue
        if child.IsA(UsdGeom.PointInstancer):
            yield from _instanced(child, correction, to_item)
            continue
        if not child.IsA(UsdGeom.Gprim):
            continue
        rgba, texture, uv_name = _look(child)
        # a fully see-through shape (a collider kept for physics) isn't drawn
        if rgba[3] <= 0:
            continue
        made = _tessellate(child, uv_name if texture else None)
        if made is None:
            continue
        world = cache.GetLocalToWorldTransform(child) * correction * to_item
        yield {**made, "vertices": _transform(made["vertices"], world), "rgba": rgba, "texture": texture if made.get("uv") is not None else None}


def _instanced(instancer_prim: Usd.Prim, correction: Gf.Matrix4d, to_item: Gf.Matrix4d) -> Iterator[dict[str, Any]]:
    instancer = UsdGeom.PointInstancer(instancer_prim)
    transforms = instancer.ComputeInstanceTransformsAtTime(Usd.TimeCode.Default(), Usd.TimeCode.Default())
    indices = instancer.GetProtoIndicesAttr().Get() or []
    prototypes = instancer.GetPrototypesRel().GetTargets()
    stage = instancer_prim.GetStage()
    to_world = UsdGeom.XformCache().GetLocalToWorldTransform(instancer_prim) * correction * to_item
    cache = UsdGeom.XformCache()
    for instance, proto_index in zip(transforms, indices):
        proto = stage.GetPrimAtPath(prototypes[int(proto_index)])
        if not proto:
            continue
        proto_frame = cache.GetLocalToWorldTransform(proto).GetInverse()
        for child in Usd.PrimRange(proto):
            if not child.IsA(UsdGeom.Gprim):
                continue
            rgba, texture, uv_name = _look(child)
            made = _tessellate(child, uv_name if texture else None)
            if made is None or rgba[3] <= 0:
                continue
            m = cache.GetLocalToWorldTransform(child) * proto_frame * instance * to_world
            yield {**made, "vertices": _transform(made["vertices"], m), "rgba": rgba, "texture": texture if made.get("uv") is not None else None}


def _transform(vertices: np.ndarray, m: Gf.Matrix4d) -> np.ndarray:
    matrix = np.array([[m[i][j] for j in range(4)] for i in range(4)])
    homogeneous = np.concatenate([vertices, np.ones((len(vertices), 1))], axis=1)
    return (homogeneous @ matrix)[:, :3]


def _fan(counts: np.ndarray) -> np.ndarray:
    """Triangles over face corners (0..sum(counts)) by fanning each polygon from its first corner."""
    if np.all(counts == 3):
        return np.arange(int(counts.sum()), dtype=np.int64).reshape(-1, 3)
    triangles = []
    start = 0
    for count in counts:
        for k in range(1, int(count) - 1):
            triangles.append((start, start + k, start + k + 1))
        start += int(count)
    return np.asarray(triangles, dtype=np.int64).reshape(-1, 3)


def _tessellate(prim: Usd.Prim, uv_name: str | None = None) -> dict[str, Any] | None:
    """A gprim's triangles in its own frame: vertices, faces, and its uv from primvar ``uv_name`` when asked."""
    import trimesh

    if prim.IsA(UsdGeom.Mesh):
        mesh = UsdGeom.Mesh(prim)
        points = mesh.GetPointsAttr().Get()
        counts = mesh.GetFaceVertexCountsAttr().Get()
        indices = mesh.GetFaceVertexIndicesAttr().Get()
        if not points or not counts or not indices:
            return None
        vertices = np.asarray(points, dtype=np.float64)
        counts_np = np.asarray(counts, dtype=np.int64)
        corners = np.asarray(indices, dtype=np.int64)
        corner_faces = _fan(counts_np)
        flip = mesh.GetOrientationAttr().Get() == UsdGeom.Tokens.leftHanded
        primvar = UsdGeom.PrimvarsAPI(mesh).GetPrimvar(uv_name) if uv_name else None
        uv = np.asarray(primvar.ComputeFlattened(), dtype=np.float64) if primvar and primvar.HasValue() else None
        interpolation = primvar.GetInterpolation() if uv is not None else None
        if uv is not None and interpolation == UsdGeom.Tokens.faceVarying and len(uv) == len(corners):
            # a uv per face corner: each corner its own vertex
            faces = corner_faces[:, ::-1] if flip else corner_faces
            return {"vertices": vertices[corners], "faces": faces, "uv": uv}
        faces = corners[corner_faces]
        faces = faces[:, ::-1] if flip else faces
        keep_uv = uv is not None and interpolation in (UsdGeom.Tokens.vertex, UsdGeom.Tokens.varying) and len(uv) == len(vertices)
        return {"vertices": vertices, "faces": faces, "uv": uv if keep_uv else None}
    made = None
    if prim.IsA(UsdGeom.Cube):
        size = float(UsdGeom.Cube(prim).GetSizeAttr().Get() or 2.0)
        made = trimesh.creation.box(extents=[size] * 3)
    elif prim.IsA(UsdGeom.Sphere):
        made = trimesh.creation.icosphere(subdivisions=2, radius=float(UsdGeom.Sphere(prim).GetRadiusAttr().Get() or 1.0))
    elif prim.IsA(UsdGeom.Cylinder):
        cylinder = UsdGeom.Cylinder(prim)
        made = trimesh.creation.cylinder(radius=float(cylinder.GetRadiusAttr().Get() or 1.0), height=float(cylinder.GetHeightAttr().Get() or 2.0), sections=24)
        made.apply_transform(_axis_turn(cylinder.GetAxisAttr().Get()))
    elif prim.IsA(UsdGeom.Capsule):
        capsule = UsdGeom.Capsule(prim)
        made = trimesh.creation.capsule(radius=float(capsule.GetRadiusAttr().Get() or 0.5), height=float(capsule.GetHeightAttr().Get() or 1.0), count=[16, 16])
        made.apply_transform(_axis_turn(capsule.GetAxisAttr().Get()))
    elif prim.IsA(UsdGeom.Cone):
        cone = UsdGeom.Cone(prim)
        height = float(cone.GetHeightAttr().Get() or 2.0)
        made = trimesh.creation.cone(radius=float(cone.GetRadiusAttr().Get() or 1.0), height=height, sections=24)
        made.apply_transform(trimesh.transformations.translation_matrix([0, 0, -height / 2]))
        made.apply_transform(_axis_turn(cone.GetAxisAttr().Get()))
    elif prim.IsA(UsdGeom.Plane):
        plane = UsdGeom.Plane(prim)
        width = float(plane.GetWidthAttr().Get() or 2.0)
        length = float(plane.GetLengthAttr().Get() or 2.0)
        made = trimesh.Trimesh(
            vertices=[[-width / 2, -length / 2, 0], [width / 2, -length / 2, 0], [width / 2, length / 2, 0], [-width / 2, length / 2, 0]],
            faces=[[0, 1, 2], [0, 2, 3]],
            process=False,
        )
        made.apply_transform(_axis_turn(plane.GetAxisAttr().Get()))
    if made is None:
        return None
    return {"vertices": np.asarray(made.vertices, dtype=np.float64), "faces": np.asarray(made.faces, dtype=np.int64), "uv": None}


def _axis_turn(axis: str | None) -> np.ndarray:
    """trimesh makes its shapes along z; USD's axis attribute may say x or y."""
    import trimesh

    if axis == "X":
        return trimesh.transformations.rotation_matrix(math.pi / 2, [0, 1, 0])
    if axis == "Y":
        return trimesh.transformations.rotation_matrix(-math.pi / 2, [1, 0, 0])
    return np.eye(4)


def _write_display_glb(out: Path, nodes: list[tuple[str, list[dict[str, Any]]]]) -> None:
    """One glTF node per item (named by its node id), one mesh per look (color, or texture) under it; Z up like the
    cooked assets."""
    import trimesh
    from PIL import Image

    import levels

    images: dict[tuple[str, tuple[float, ...] | None], Any] = {}

    def image(path: str, gain: tuple[float, ...] | None = None) -> Any:
        if (path, gain) not in images:
            try:
                full = Image.open(path).convert("RGBA")
                # drawn at the coarsest level: its texture shrunk as levels.py shrinks a low level's
                scale = float(np.sqrt(levels.LEVELS["low"]))
                shrunk = full.resize((max(1, round(full.width * scale)), max(1, round(full.height * scale))))
                if gain is not None:
                    pixels = np.asarray(shrunk, dtype=np.float32)
                    pixels[..., :3] *= np.asarray(gain, dtype=np.float32)
                    shrunk = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), "RGBA")
                images[(path, gain)] = shrunk
            except OSError:
                images[(path, gain)] = None
        return images[(path, gain)]

    # one material per look, shared by every node (so each image is in the file once)
    materials: dict[tuple[Any, ...], Any] = {}

    def material(rgba: tuple[float, ...], texture: str | None) -> Any:
        key = (rgba, texture)
        if key not in materials:
            # a tint brighter than 1 (a gain) can't be a glTF color factor: it goes into the texture's pixels instead
            gain = tuple(rgba[:3]) if texture and max(rgba[:3]) > 1 else None
            materials[key] = trimesh.visual.material.PBRMaterial(
                baseColorFactor=[int(round(c * 255)) for c in ((1.0, 1.0, 1.0, rgba[3]) if gain else rgba)],
                baseColorTexture=image(texture, gain) if texture else None,
                metallicFactor=0.0,
                roughnessFactor=0.8,
                doubleSided=True,
                alphaMode="BLEND" if rgba[3] < 1 else "OPAQUE",
            )
        return materials[key]

    scene = trimesh.Scene()
    for node, parts in nodes:
        by_look: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for part in parts:
            texture = part["texture"] if part["texture"] and image(part["texture"]) is not None else None
            key = (tuple(round(float(c), 3) for c in part["rgba"]), texture)
            by_look.setdefault(key, []).append(part)
        scene.graph.update(frame_to=node, frame_from=scene.graph.base_frame)
        for k, ((rgba, texture), chunks) in enumerate(by_look.items()):
            offset = 0
            all_vertices, all_faces, all_uv = [], [], []
            for chunk in chunks:
                all_vertices.append(chunk["vertices"])
                all_faces.append(chunk["faces"] + offset)
                if texture:
                    all_uv.append(chunk["uv"])
                offset += len(chunk["vertices"])
            mesh = trimesh.Trimesh(vertices=np.concatenate(all_vertices), faces=np.concatenate(all_faces), process=False)
            mesh.visual = trimesh.visual.TextureVisuals(uv=np.concatenate(all_uv) if texture else None, material=material(rgba, texture))
            scene.add_geometry(mesh, geom_name=f"{node}_c{k}", node_name=f"{node}_c{k}", parent_node_name=node)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = scene.export(file_type="glb") if nodes else _empty_glb()
    out.write_bytes(data)


def _empty_glb() -> bytes:
    import struct

    payload = json.dumps({"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0}).encode()
    payload += b" " * ((4 - len(payload) % 4) % 4)
    return struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(payload)) + struct.pack("<II", len(payload), 0x4E4F534A) + payload


# ---------------------------------------------------------------- exporting: a directory of USD files, or one .usdz


def export(desc: dict[str, Any], out: Path, form: str, cache_dir: Path, root_file: str = "scene.usda", clean: bool = False) -> dict[str, Any]:
    """The world as ``dir`` (out/<root_file> and every file it uses, relative) or ``usdz`` (one package at out)."""
    out = Path(out)
    with tempfile.TemporaryDirectory(prefix="dwb-export-") as scratch:
        scene = Path(scratch) / (root_file if form != "usdz" else "scene.usda")
        write_scene(desc, scene, cache_dir)
        if form == "usdz":
            out.parent.mkdir(parents=True, exist_ok=True)
            flat = Path(scratch) / "localized"
            UsdUtils.LocalizeAsset(str(scene), str(flat))
            stamp_versions(flat / "scene.usda")
            if out.exists():
                out.unlink()
            if not UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(flat / "scene.usda")), str(out)):
                raise RuntimeError(f"could not write {out}")
            files = [str(out)]
        else:
            if clean and out.exists() and _ours(out / root_file):
                # an earlier export of this world: start over, so no file of it lingers
                shutil.rmtree(out)
            out.mkdir(parents=True, exist_ok=True)
            UsdUtils.LocalizeAsset(str(scene), str(out))
            stamp_versions(out / root_file)
            files = sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file())
    written = out / root_file if form != "usdz" else out
    return {"path": str(written), "files": files, "unresolved": unresolved(str(written))}


def model_sizes(paths: list[str]) -> dict[str, list[float]]:
    """Each USD model's bounding box size (its default prim, as drawn)."""
    sizes = {}
    for path in paths:
        stage = Usd.Stage.Open(path, Usd.Stage.LoadAll)
        root = stage.GetDefaultPrim() if stage else None
        if not root:
            continue
        box = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render]).ComputeWorldBound(root).ComputeAlignedRange()
        sizes[path] = [0.0, 0.0, 0.0] if box.IsEmpty() else [round(float(v), 4) for v in box.GetSize()]
    return sizes


def _ours(scene: Path) -> bool:
    """Whether World Builder wrote this scene file."""
    try:
        return WB in Sdf.Layer.OpenAsAnonymous(str(scene)).customLayerData
    except Exception:  # noqa: BLE001  (not a USD file: not ours)
        return False


def unresolved(path: str) -> list[str]:
    """Asset paths a USD file (and the layers it uses) names but that don't resolve."""
    layers, assets, missing = UsdUtils.ComputeAllDependencies(Sdf.AssetPath(path))
    return [str(m) for m in missing]


# ---------------------------------------------------------------- the clip check and view images, on a USD scene


def clips(scene: str, owners: dict[str, dict[str, Any]], tolerance: float = 0.02, reach: float = 0.0) -> dict[str, Any]:
    """Interpenetrating item pairs, and (``reach`` > 0) pairs that come within reach without touching: each owner's geoms
    move into a free body of its own, then one mj_forward with every geom's margin at reach."""
    import mujoco
    import mujoco._usd  # noqa: F401  (MuJoCo's USD reader)

    spec = mujoco.MjSpec.from_file(_collision_only(str(scene)))
    spec.option.gravity = [0, 0, 0]
    root = Usd.Stage.Open(str(scene)).GetDefaultPrim().GetPath()
    # owners name prims under the root with World Builder's names; the scene has them as USD prim names
    owners = {str(root.AppendPath(Sdf.Path("/".join(_name(part) for part in key.split("/"))))): value for key, value in owners.items()}
    ordered = sorted(owners, key=len, reverse=True)

    def owner_of(name: str) -> str | None:
        for path in ordered:
            if name == path or name.startswith(path + "/"):
                return path
        return None

    holders: dict[str, Any] = {}
    for geom in list(spec.geoms):
        owner = owner_of(geom.name or "")
        if owner is None or owners[owner].get("support"):
            continue
        # a ground plane is what things stand on (and MuJoCo allows one only in the world body)
        if geom.type == mujoco.mjtGeom.mjGEOM_PLANE:
            continue
        body = holders.get(owner)
        if body is None:
            body = spec.worldbody.add_body(name=f"clip::{owner}")
            body.explicitinertial = True
            body.mass = 1.0
            body.inertia = [1.0, 1.0, 1.0]
            body.add_freejoint()
            holders[owner] = body
        parent = geom.parent
        world = _geom_world(spec, geom, parent)
        copy = body.add_geom()
        for field in ("type", "size", "contype", "conaffinity", "group", "meshname", "margin", "gap"):
            try:
                setattr(copy, field, getattr(geom, field))
            except Exception:  # noqa: BLE001  (a field this MuJoCo lacks)
                pass
        copy.name = f"clip::{geom.name}"
        copy.margin = max(float(copy.margin), reach)
        copy.pos, copy.quat = world
        # switched off, not deleted: each MjSpec delete rebuilds the spec's lists, so thousands of them took minutes
        geom.contype = 0
        geom.conaffinity = 0
    # contacts need no texture coordinates (and a visual mesh's face-varying ones fail MuJoCo's compile)
    for mesh in spec.meshes:
        mesh.usertexcoord = []
        mesh.userfacetexcoord = []
    # nothing is simulated: every body gets a stand-in inertia (one whose geoms moved out has none of its own)
    for body in spec.bodies:
        if body.name != "world":
            body.explicitinertial = True
            body.mass = 1.0
            body.inertia = [1.0, 1.0, 1.0]
    model = spec.compile()
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    pairs: dict[tuple[str, str], dict[str, Any]] = {}
    near: dict[tuple[str, str], dict[str, Any]] = {}
    for contact in data.contact[: data.ncon]:
        if -tolerance <= contact.dist <= 0 or contact.dist > reach:
            continue
        names = []
        for geom in (contact.geom1, contact.geom2):
            body = model.body(int(model.geom_bodyid[geom])).name
            names.append(body[len("clip::"):] if body.startswith("clip::") else None)
        if None in names or names[0] == names[1]:
            continue
        a, b = sorted(names)  # type: ignore[type-var]
        if contact.dist > 0:
            gap = round(float(contact.dist), 4)
            if (a, b) not in near or gap < near[(a, b)]["gap_m"]:
                near[(a, b)] = {
                    "a": {k: owners[a].get(k) for k in ("key", "name", "kind")},
                    "b": {k: owners[b].get(k) for k in ("key", "name", "kind")},
                    "gap_m": gap,
                    "at": [round(float(v), 3) for v in contact.pos],
                }
            continue
        depth = round(-float(contact.dist), 3)
        known = pairs.get((a, b))
        if known is None or depth > known["depth_m"]:
            pairs[(a, b)] = {
                "a": {k: owners[a].get(k) for k in ("key", "name", "kind")},
                "b": {k: owners[b].get(k) for k in ("key", "name", "kind")},
                "depth_m": depth,
                "at": [round(float(v), 3) for v in contact.pos],
            }
    found = sorted(pairs.values(), key=lambda clip: -float(clip["depth_m"]))
    gaps = sorted(near.values(), key=lambda gap: float(gap["gap_m"]))
    return {"tolerance_m": tolerance, "clips": found, **({"reach_m": reach, "gaps": gaps} if reach > 0 else {})}


def _collision_only(scene: str) -> str:
    """A layer beside ``scene`` that has it with every subtree holding no collider deactivated: what a contact check reads
    (a street's visual meshes were tens of thousands of geoms and most of the time)."""
    stage = Usd.Stage.Open(scene)
    hidden: list[Sdf.Path] = []
    # an instance is as its prototype, which many share: each is looked into once
    prototypes: dict[Sdf.Path, bool] = {}

    def holds(prim: Usd.Prim) -> bool:
        if prim.HasAPI(UsdPhysics.CollisionAPI):
            return True
        return any(holds(child) for child in prim.GetChildren())

    def colliders(prim: Usd.Prim) -> bool:
        if prim.HasAPI(UsdPhysics.CollisionAPI):
            return True
        if prim.IsInstance():
            prototype = prim.GetPrototype()
            if prototype.GetPath() not in prototypes:
                prototypes[prototype.GetPath()] = holds(prototype)
            return prototypes[prototype.GetPath()]
        children = prim.GetChildren()
        found = [colliders(child) for child in children]
        if any(found):
            hidden.extend(child.GetPath() for child, kept in zip(children, found) if not kept)
            return True
        return False

    for top in stage.GetPseudoRoot().GetChildren():
        if not colliders(top):
            hidden.append(top.GetPath())
    out = str(Path(scene).with_name(Path(scene).stem + "_collision.usda"))
    layer = Sdf.Layer.CreateAnonymous(".usda")
    layer.subLayerPaths.append(scene)
    for path in hidden:
        Sdf.CreatePrimInLayer(layer, path).active = False
    layer.Export(out)
    return out


def _geom_world(spec: Any, geom: Any, parent: Any) -> tuple[list[float], list[float]]:
    """A geom's pose in the world (bodies of static scenes from USD are usually the world body; nested ones add up)."""
    import mujoco

    pos = np.asarray(geom.pos, dtype=np.float64)
    quat = np.asarray(geom.quat, dtype=np.float64)
    body = parent
    while body is not None and body.name != "world":
        body_quat = np.asarray(body.quat, dtype=np.float64)
        rotated = np.zeros(3)
        mujoco.mju_rotVecQuat(rotated, pos, body_quat)
        pos = rotated + np.asarray(body.pos, dtype=np.float64)
        combined = np.zeros(4)
        mujoco.mju_mulQuat(combined, body_quat, quat)
        quat = combined
        body = body.parent
    return pos.tolist(), quat.tolist()


def render_view(scene: str, camera: str, width: int, height: int, out: str) -> dict[str, Any]:
    """A PNG of one Camera prim of a USD scene, through MuJoCo's renderer."""
    import mujoco
    import mujoco._usd  # noqa: F401
    from PIL import Image

    spec = mujoco.MjSpec.from_file(str(scene))
    spec.visual.global_.offwidth = max(int(width), 640)
    spec.visual.global_.offheight = max(int(height), 480)
    model = spec.compile()
    data = mujoco.MjData(model)
    mujoco.mj_forward(model, data)
    found = -1
    for index in range(model.ncam):
        name = model.camera(index).name
        if name == camera or name.endswith("/" + camera):
            found = index
            break
    if found < 0:
        raise ValueError(f"no camera {camera!r} in {scene}")
    with mujoco.Renderer(model, int(height), int(width)) as renderer:
        renderer.update_scene(data, camera=found)
        Image.fromarray(renderer.render()).save(out)
    return {"path": out}
