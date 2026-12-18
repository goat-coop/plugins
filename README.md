# GOAT Plugins for GSlicer

Example MicroPython (`goat`) plugins for [GSlicer](https://github.com/goat-coop/gslicer).

## Installing a Plugin in GSlicer

1. Open **Settings → Plugins** in GSlicer.
2. Paste a raw `.py` URL (for example, `https://raw.githubusercontent.com/goat-coop/plugins/main/test_cube_1cm.py`) into the URL field and click **Install**, or upload a `.py` file directly.

## Examples

- **`test_cube_1cm.py`** — Minimal example: generates a 10 × 10 × 10 mm (1 cm³) test cube via `goat.mesh.load_triangles`.
- **`ooze_calibration.py`** — Two-tower stringing/ooze test driven by `goat.drool()`.
- **`parametric_cad.py`** — Parametric CAD primitives (boxes, cylinders, gears, enclosures) in Python.
- **`painted_fur.py`** — Surface-normal & height-masked fuzzy skin fur painter.
- **`doll_hair.py`** — Variable-thickness painted hair strands per layer.
- **`multi_filament.py`** — Dual-extruder / multi-filament tool assignment hooks.
- **`meshy_ai.py`** — Meshy AI prompt-to-3D + `.obj` loader.
- **`fuzzy_waves.py`** — Sinusoidal perimeter wave modifier.
- **`cmyk_gradient.py`** — Z-height CMYK color mixing gradient.
- **`stl_loader.py`** — Custom ASCII/binary STL importer hook.
