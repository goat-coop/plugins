"""1 cm Test Cube — minimal GSlicer ``goat`` plugin example.

Generates a 10 x 10 x 10 mm cube (1 cm^3) directly in Python and loads it
onto the GSlicer build plate using ``goat.mesh.load_triangles``.
"""

import goat


def _box_triangles(sx, sy, sz):
    """Return 12 outward-wound triangles for an axis-aligned box on Z=0..sz."""
    hx, hy = sx * 0.5, sy * 0.5
    v = [
        (-hx, -hy, 0.0), (hx, -hy, 0.0), (hx, hy, 0.0), (-hx, hy, 0.0),
        (-hx, -hy, sz),  (hx, -hy, sz),  (hx, hy, sz),  (-hx, hy, sz),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom (Z=0)
        (4, 5, 6), (4, 6, 7),  # top (Z=sz)
        (0, 1, 5), (0, 5, 4),  # front
        (1, 2, 6), (1, 6, 5),  # right
        (2, 3, 7), (2, 7, 6),  # back
        (3, 0, 4), (3, 4, 7),  # left
    ]
    return [[v[a], v[b], v[c]] for a, b, c in faces]


@goat.ui.action("spawn_1cm_cube", label="Generate 1 cm Test Cube")
def spawn_1cm_cube(_vals):
    tris = _box_triangles(10.0, 10.0, 10.0)
    goat.mesh.load_triangles("test_cube_1cm.stl", tris)
    goat.toast("Loaded 10 x 10 x 10 mm test cube")


goat.ui.panel(
    "test_cube_1cm",
    "1 cm Test Cube",
    [
        {"id": "spawn_1cm_cube", "type": "button", "label": "Generate 1 cm Test Cube"},
    ],
)
