"""A world's spline network (project.splines) authored into its USD stage: what usd_world.py writes for every save
and export.

    author(stage, Sdf.Path("/World/splines"), spec)

Under the path: `visual`, an Xform with a "lod" variant set (high, medium, low: World Builder's own levels), one
Mesh per look in each (the ground and its paint), and `collision`, one convex prism per low-level ground triangle
seen from above (MuJoCo's collision group, guide purpose), so a robot walks the same surface at every level. The
holder is marked generated: reading the world back skips it (the network lives in the project's data).
"""
from __future__ import annotations

import json

import numpy as np
from pxr import Gf, Sdf, UsdGeom, UsdPhysics, UsdShade, Vt

from .network import build
from .usda import DEFAULT_TINT

LEVELS = ("high", "medium", "low")
COLLISION_GROUP = 1  # sim2's: its lidars cast on groups 0 and 3


def _looks(stage, path, looks):
    out = {}
    for lk in looks:
        tint = DEFAULT_TINT.get(lk, (0.5, 0.5, 0.5))
        mat = UsdShade.Material.Define(stage, path.AppendChild(lk))
        sh = UsdShade.Shader.Define(stage, path.AppendChild(lk).AppendChild("surface"))
        sh.CreateIdAttr("UsdPreviewSurface")
        sh.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*tint))
        sh.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.85)
        mat.CreateSurfaceOutput().ConnectToSource(sh.ConnectableAPI(), "surface")
        out[lk] = mat
    return out


def _mesh(stage, path, positions, uvs=None):
    P = np.asarray(positions, np.float32).reshape(-1, 3)
    m = UsdGeom.Mesh.Define(stage, path)
    m.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(P))
    m.CreateFaceVertexCountsAttr(Vt.IntArray([3] * (len(P) // 3)))
    m.CreateFaceVertexIndicesAttr(Vt.IntArray(list(range(len(P)))))
    m.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    if uvs is not None:
        UsdGeom.PrimvarsAPI(m).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex).Set(
            Vt.Vec2fArray.FromNumpy(np.asarray(uvs, np.float32).reshape(-1, 2)))
    return m


def author(stage, path, spec, depth=0.3):
    """Author the network at `path` (an Sdf.Path). Returns {level: triangles, "collision": prisms, "open_edges": n}."""
    spec = dict(spec)
    spec["levels"] = list(LEVELS)
    r = build(spec, with_log=False)
    holder = UsdGeom.Xform.Define(stage, path)
    holder.GetPrim().SetCustomDataByKey("dim_world_builder:generated", json.dumps("splines"))  # as usd_world._custom
    visual = UsdGeom.Xform.Define(stage, path.AppendChild("visual"))
    looks = _looks(stage, path.AppendChild("Looks"), sorted({m["look"] for lv in r["levels"].values() for m in lv["meshes"]}))
    vs = visual.GetPrim().GetVariantSets().AddVariantSet("lod")
    for lv in LEVELS:
        vs.AddVariant(lv)
        vs.SetVariantSelection(lv)
        with vs.GetVariantEditContext():
            for m in r["levels"][lv]["meshes"]:
                mesh = _mesh(stage, path.AppendChild("visual").AppendChild(m["look"]), m["positions"], m["uvs"])
                UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(looks[m["look"]])
    vs.SetVariantSelection("high")
    UsdGeom.Scope.Define(stage, path.AppendChild("collision"))
    k = 0
    for m in r["levels"]["low"]["meshes"]:
        if m["overlay"]:
            continue
        P = np.asarray(m["positions"], float).reshape(-1, 3, 3)
        for tri in P:
            a, b, c = tri
            if abs((b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])) < 2e-4:
                continue  # a curb's face (or a sliver) seen edge-on: its neighbours' prisms hold it
            bot = tri.copy()
            bot[:, 2] = tri[:, 2].min() - depth
            V = np.r_[tri, bot]
            faces = [[0, 1, 2], [5, 4, 3], [0, 3, 4, 1], [1, 4, 5, 2], [2, 5, 3, 0]]
            prism = UsdGeom.Mesh.Define(stage, path.AppendChild("collision").AppendChild(f"c{k}"))
            prism.CreatePointsAttr(Vt.Vec3fArray.FromNumpy(V.astype(np.float32)))
            prism.CreateFaceVertexCountsAttr(Vt.IntArray([len(f) for f in faces]))
            prism.CreateFaceVertexIndicesAttr(Vt.IntArray([i for f in faces for i in f]))
            p = prism.GetPrim()
            UsdPhysics.CollisionAPI.Apply(p)
            UsdPhysics.MeshCollisionAPI.Apply(p).CreateApproximationAttr(UsdPhysics.Tokens.convexHull)
            UsdGeom.Imageable(p).CreatePurposeAttr(UsdGeom.Tokens.guide)
            p.AddAppliedSchema("MjcCollisionAPI")
            p.CreateAttribute("mjc:group", Sdf.ValueTypeNames.Int, custom=False, variability=Sdf.VariabilityUniform).Set(COLLISION_GROUP)
            k += 1
    return {**{lv: r["levels"][lv]["triangles"] for lv in LEVELS}, "collision": k, "open_edges": sum(len(v["open_edges"]) for v in r["levels"].values())}
