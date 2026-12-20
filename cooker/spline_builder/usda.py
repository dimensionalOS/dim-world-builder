"""A built spline network as USD (text, no pxr needed): one Xform per level under /splines (a `lod` variant set
picks one), one Mesh per look, UsdPreviewSurface materials from a materials spec (flat colours by default).

    from spline_builder.usda import write
    write("out.usda", result, materials)     # result: network.build(spec); materials: {level: {look: spec}}

A material spec: {"tint": [r, g, b] (linear), "color": path, "normal": path, "roughness": path, "tile_m": m,
"alpha": bool}: textured looks read st (the mesh's uvs in metres / tile).
"""
from __future__ import annotations

from pathlib import Path

DEFAULT_TINT = {"asphalt": (0.085, 0.085, 0.09), "gutter": (0.36, 0.35, 0.33), "curb": (0.5, 0.49, 0.46), "slab": (0.42, 0.41, 0.39),
                "ramp": (0.46, 0.45, 0.42), "paint_white": (0.8, 0.8, 0.78), "paint_yellow": (0.75, 0.55, 0.08), "warning": (0.8, 0.6, 0.1)}


def _f(v):
    return f"{v:.5g}"


def _material(path, look, spec):
    tint = spec.get("tint") or DEFAULT_TINT.get(look, (0.5, 0.5, 0.5))
    lines = [f'    def Material "{look}"', "    {", f"        token outputs:surface.connect = <{path}/{look}/surface.outputs:surface>",
             '        def Shader "surface"', "        {", '            uniform token info:id = "UsdPreviewSurface"', "            float inputs:metallic = 0"]
    tex = spec.get("color")
    if tex:
        lines += [f"            color3f inputs:diffuseColor.connect = <{path}/{look}/color.outputs:rgb>"]
        if spec.get("alpha"):
            lines += [f"            float inputs:opacity.connect = <{path}/{look}/color.outputs:a>"]
        if spec.get("normal"):
            lines += [f"            normal3f inputs:normal.connect = <{path}/{look}/normal.outputs:rgb>"]
        lines += [f"            float inputs:roughness.connect = <{path}/{look}/roughness.outputs:r>" if spec.get("roughness") else "            float inputs:roughness = 0.75"]
    else:
        lines += [f"            color3f inputs:diffuseColor = ({_f(tint[0])}, {_f(tint[1])}, {_f(tint[2])})", "            float inputs:roughness = 0.85"]
    lines += ["            token outputs:surface", "        }"]
    if tex:
        lines += ['        def Shader "uv"', "        {", '            uniform token info:id = "UsdPrimvarReader_float2"', '            string inputs:varname = "st"',
                  "            float2 outputs:result", "        }"]
        for key, raw, out in (("color", False, "float3 outputs:rgb\n            float outputs:a"), ("normal", True, "float3 outputs:rgb"), ("roughness", True, "float outputs:r")):
            f = spec.get(key)
            if not f:
                continue
            extra = '            token inputs:sourceColorSpace = "raw"\n' if raw else ""
            if key == "normal":
                extra += "            float4 inputs:scale = (2, 2, 2, 1)\n            float4 inputs:bias = (-1, -1, -1, 0)\n"
            if key == "color" and spec.get("alpha"):
                extra += f"            float4 inputs:scale = ({_f(tint[0])}, {_f(tint[1])}, {_f(tint[2])}, 1)\n"
            lines += [f'        def Shader "{key}"', "        {", '            uniform token info:id = "UsdUVTexture"', f"            asset inputs:file = @{Path(f).expanduser()}@",
                      extra.rstrip("\n") if extra else "", '            token inputs:wrapS = "repeat"', '            token inputs:wrapT = "repeat"',
                      f"            float2 inputs:st.connect = <{path}/{look}/uv.outputs:result>", f"            {out}", "        }"]
    lines += ["    }"]
    return "\n".join(x for x in lines if x != "")


def write(out, result, materials=None, root="splines", default_level=None):
    """result: network.build's; materials: {level: {look: spec}} (missing: flat colours). Returns the path."""
    materials = materials or {}
    levels = list(result["levels"])
    default_level = default_level or levels[-1]
    t = ["#usda 1.0", "(", f'    defaultPrim = "{root}"', "    metersPerUnit = 1", '    upAxis = "Z"', ")", "",
         f'def Xform "{root}" (', "    variants = {", f'        string lod = "{default_level}"', "    }", '    prepend variantSets = "lod"', ")", "{",
         '    variantSet "lod" = {']
    for lv in levels:
        t.append(f'        "{lv}" {{')
        for other in levels:
            if other != lv:
                t.append(f'            over "{other}" (active = false) {{ }}')
        t.append("        }")
    t.append("    }")
    for lv in levels:
        t.append(f'    def Scope "{lv}"')
        t.append("    {")
        t.append('        def Scope "Looks"')
        t.append("        {")
        looks = sorted({m["look"] for m in result["levels"][lv]["meshes"]})
        for lk in looks:
            spec = (materials.get(lv) or {}).get(lk) or {}
            t.append("\n".join("    " + x for x in _material(f"/{root}/{lv}/Looks", lk, spec).split("\n")))
        t.append("        }")
        for m in result["levels"][lv]["meshes"]:
            lk = m["look"]
            spec = (materials.get(lv) or {}).get(lk) or {}
            tile = float(spec.get("tile_m", 1.0))
            P = m["positions"]
            n = len(P) // 3
            pts = ", ".join(f"({_f(P[3 * i])}, {_f(P[3 * i + 1])}, {_f(P[3 * i + 2])})" for i in range(n))
            uv = ", ".join(f"({_f(m['uvs'][2 * i] / tile)}, {_f(m['uvs'][2 * i + 1] / tile)})" for i in range(n))
            t += [f'        def Mesh "{lk}" (', '            prepend apiSchemas = ["MaterialBindingAPI"]', "        )", "        {",
                  f"            int[] faceVertexCounts = [{', '.join(['3'] * (n // 3))}]", f"            int[] faceVertexIndices = [{', '.join(str(i) for i in range(n))}]",
                  f"            point3f[] points = [{pts}]", f'            texCoord2f[] primvars:st = [{uv}] (interpolation = "vertex")',
                  '            uniform token subdivisionScheme = "none"', f'            string dimos:spline:part = "{lk}"',
                  f"            rel material:binding = </{root}/{lv}/Looks/{lk}>", "        }"]
        t.append("    }")
    t.append("}")
    Path(out).write_text("\n".join(t) + "\n")
    return out
