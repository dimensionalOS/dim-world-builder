"""spline_builder: networks of swept cross-sections (roads, sidewalks; later rivers) for World Builder.

spline_kit is the core (paths, profiles swept as strips, node pieces from their arms' mouths, the seam-closing
join, one welded vertex pool, the watertight check, the step log); road_kit and sidewalk_kit are kinds on it;
network builds a JSON spec (what the editor saves as a project's `splines`); usda writes USD; cli is what the
backend runs. See cooker/README_spline_builder.md.
"""
