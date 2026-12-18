"""Two-Tower Ooze & Stringing Calibration — GSlicer ``goat`` plugin.

Generates a fast (~8 min) 2-tower stringing test (two 8x8x25 mm pillars
spaced 20 mm apart on a 1 mm shared baseplate) and applies ``drool_level``
so GSlicer's coasting, wipe-back, and interior combing tune automatically.
"""

import goat

goat.plugin(
    "ooze_calibration",
    "Ooze / Stringing Test",
    version="0.1.0",
    description="Two-tower stringing test driven by material drool_level",
)


def _add_box(mesh, cx, cy, z0, sx, sy, sz):
    hx, hy = sx * 0.5, sy * 0.5
    z1 = z0 + sz
    p000 = (cx - hx, cy - hy, z0)
    p100 = (cx + hx, cy - hy, z0)
    p110 = (cx + hx, cy + hy, z0)
    p010 = (cx - hx, cy + hy, z0)
    p001 = (cx - hx, cy - hy, z1)
    p101 = (cx + hx, cy - hy, z1)
    p111 = (cx + hx, cy + hy, z1)
    p011 = (cx - hx, cy + hy, z1)
    mesh.add_quad(p000, p010, p110, p100)
    mesh.add_quad(p001, p101, p111, p011)
    mesh.add_quad(p000, p100, p101, p001)
    mesh.add_quad(p100, p110, p111, p101)
    mesh.add_quad(p110, p010, p011, p111)
    mesh.add_quad(p010, p000, p001, p011)


def _spawn_ooze_towers(vals):
    gap = float(vals.get("gap_mm", 20.0))
    drool = float(vals.get("drool_level", goat.drool()))
    drool = max(0.0, min(1.0, drool))
    coast = round(0.4 + 1.4 * drool, 1)

    m = goat.Mesh("ooze_calibration")
    _add_box(m, 0.0, 0.0, 0.0, gap + 14.0, 14.0, 1.0)
    _add_box(m, -gap * 0.5 - 4.0, 0.0, 1.0, 8.0, 8.0, 24.0)
    _add_box(m, gap * 0.5 + 4.0, 0.0, 1.0, 8.0, 8.0, 24.0)
    goat.mesh.submit(m, "ooze_calibration.stl")
    goat.apply_settings({
        "drool_level": drool,
        "coast_distance": coast,
        "combing": True,
    })
    goat.toast("Loaded 2-tower ooze test (drool=%.2f, coast=%.1f mm)" % (drool, coast))


goat.ui.slider("drool_level", "Drool Level (0-1)", 0.0, 1.0, 0.05, round(goat.drool(), 2))
goat.ui.number("gap_mm", "Tower Gap (mm)", 5.0, 60.0, 5.0, 20.0)
goat.ui.button("spawn_ooze_towers", "Generate 2-Tower Ooze Test", _spawn_ooze_towers)
