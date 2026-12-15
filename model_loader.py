"""Single STL, Multi-STL, and 3MF Model Loader tool for GSlicer.

Load this script in GSlicer's Tools tab, then open `.stl` or `.3mf` files
from the main toolbar ("Open Model" / drag-and-drop).
"""

import array
import deflate
import gc
import io
import struct
import goat

goat.plugin(
    "model_loader",
    "Model Loader (STL / 3MF)",
    "0.1.0",
    "Loads single STL, multi-STL plate layouts, and 3MF archives",
)

goat.ui.toggle("multi_plate", "Add to Plate (Multi-Model)", default=False)
goat.ui.number("spacing", "Plate Spacing (mm)", min_val=0.0, max_val=50.0, step=1.0, default=6.0)

_PLATE_MESHES = []


def _parse_stl_bytes(filename, data_bytes):
    raw = bytes(data_bytes)
    if len(raw) >= 84 and not raw[:5].lower() == b"solid":
        return goat.mesh.Mesh.parse_binary_stl(raw, filename)
    try:
        return goat.mesh.Mesh.parse_ascii_stl(raw.decode("utf-8"), filename)
    except Exception:
        return goat.mesh.Mesh.parse_binary_stl(raw, filename)


def _unzip_entries(data):
    """Read ZIP entries via the End of Central Directory (handles bit-3 descriptors)."""
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 22 > len(data):
        raise ValueError("Invalid 3MF: missing ZIP central directory")
    total_entries = struct.unpack_from("<H", data, eocd + 10)[0]
    cd_offset = struct.unpack_from("<I", data, eocd + 16)[0]
    entries = {}
    pos = cd_offset
    for _ in range(total_entries):
        if pos + 46 > len(data) or data[pos:pos + 4] != b"PK\x01\x02":
            break
        method = struct.unpack_from("<H", data, pos + 10)[0]
        comp_size = struct.unpack_from("<I", data, pos + 20)[0]
        name_len, extra_len, cmt_len = struct.unpack_from("<HHH", data, pos + 28)
        lfh_off = struct.unpack_from("<I", data, pos + 42)[0]
        name = data[pos + 46:pos + 46 + name_len].decode("utf-8", "ignore")
        pos += 46 + name_len + extra_len + cmt_len
        if lfh_off + 30 > len(data) or data[lfh_off:lfh_off + 4] != b"PK\x03\x04":
            continue
        lf_name_len, lf_extra_len = struct.unpack_from("<HH", data, lfh_off + 26)
        payload_off = lfh_off + 30 + lf_name_len + lf_extra_len
        comp = data[payload_off:payload_off + comp_size]
        if method == 0:
            entries[name] = comp
        elif method == 8:
            with deflate.DeflateIO(io.BytesIO(comp), deflate.RAW) as d:
                entries[name] = d.read()
    return entries


def _attr(tag, key):
    for q in ('"', "'"):
        pat = key + "=" + q
        idx = tag.find(pat)
        if idx >= 0:
            start = idx + len(pat)
            end = tag.find(q, start)
            if end >= 0:
                return tag[start:end]
    return None


def _apply_3mf_transform(v, m):
    if m is None:
        return v
    x, y, z = v
    return (
        m[0] * x + m[3] * y + m[6] * z + m[9],
        m[1] * x + m[4] * y + m[7] * z + m[10],
        m[2] * x + m[5] * y + m[8] * z + m[11],
    )


def _parse_3mf_bytes(filename, data_bytes):
    entries = _unzip_entries(bytes(data_bytes))
    model_xml = None
    for name, content in entries.items():
        if name.lower().endswith(".model"):
            model_xml = content.decode("utf-8", "ignore")
            break
    del entries
    gc.collect()
    if not model_xml:
        raise ValueError("Invalid 3MF: no .model XML found")

    objects = {}
    items = []
    cur_obj_id = None
    cur_verts = None
    cur_tris = None
    pos = 0
    n = len(model_xml)
    while pos < n:
        lt = model_xml.find("<", pos)
        if lt < 0:
            break
        gt = model_xml.find(">", lt + 1)
        if gt < 0:
            break
        tag = model_xml[lt + 1:gt].strip()
        pos = gt + 1
        if not tag or tag.startswith("?") or tag.startswith("!"):
            continue
        if tag.startswith("/"):
            if tag == "/object" and cur_obj_id is not None:
                objects[cur_obj_id] = (cur_verts, cur_tris)
                cur_obj_id = None
            continue
        name = tag.split()[0].rstrip("/")
        if name == "object":
            cur_obj_id = _attr(tag, "id")
            cur_verts = array.array("f")
            cur_tris = array.array("I")
        elif name == "vertex" and cur_verts is not None:
            cur_verts.append(float(_attr(tag, "x") or 0.0))
            cur_verts.append(float(_attr(tag, "y") or 0.0))
            cur_verts.append(float(_attr(tag, "z") or 0.0))
        elif name == "triangle" and cur_tris is not None:
            cur_tris.append(int(_attr(tag, "v1") or 0))
            cur_tris.append(int(_attr(tag, "v2") or 0))
            cur_tris.append(int(_attr(tag, "v3") or 0))
        elif name == "item":
            oid = _attr(tag, "objectid")
            tf = _attr(tag, "transform")
            mat = [float(x) for x in tf.split()] if tf else None
            if mat and len(mat) != 12:
                mat = None
            if oid:
                items.append((oid, mat))

    del model_xml
    gc.collect()

    out = goat.mesh.Mesh(filename)
    floats = out._floats
    targets = [(oid, None) for oid in objects] if not items else items
    for oid, mat in targets:
        if oid not in objects:
            continue
        verts, tris = objects[oid]
        if mat is None:
            for j in range(0, len(tris), 3):
                a = tris[j] * 3
                b = tris[j + 1] * 3
                c = tris[j + 2] * 3
                floats.append(verts[a])
                floats.append(verts[a + 1])
                floats.append(verts[a + 2])
                floats.append(verts[b])
                floats.append(verts[b + 1])
                floats.append(verts[b + 2])
                floats.append(verts[c])
                floats.append(verts[c + 1])
                floats.append(verts[c + 2])
        else:
            for j in range(0, len(tris), 3):
                for k in (tris[j] * 3, tris[j + 1] * 3, tris[j + 2] * 3):
                    vx, vy, vz = _apply_3mf_transform((verts[k], verts[k + 1], verts[k + 2]), mat)
                    floats.append(vx)
                    floats.append(vy)
                    floats.append(vz)
    if out.triangle_count() == 0:
        raise ValueError("3MF contained no triangles")
    return out


def _mesh_bounds(m):
    f = m.to_f32_array()
    xs = f[0::3]
    ys = f[1::3]
    zs = f[2::3]
    return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)


def _submit_plate(spacing):
    if not _PLATE_MESHES:
        return
    if len(_PLATE_MESHES) == 1:
        m = _PLATE_MESHES[0]
        goat.mesh.submit(m, m.name)
        return
    bounds = [_mesh_bounds(m) for m in _PLATE_MESHES]
    widths = [b[1] - b[0] for b in bounds]
    total_w = sum(widths) + spacing * (len(_PLATE_MESHES) - 1)
    cursor_x = -0.5 * total_w
    combined = goat.mesh.Mesh("plate_" + str(len(_PLATE_MESHES)) + "_models")
    for m, b, w in zip(_PLATE_MESHES, bounds, widths):
        dx = cursor_x - b[0]
        dy = -0.5 * (b[2] + b[3])
        dz = -b[4]
        f = m.to_f32_array()
        for i in range(0, len(f), 9):
            combined.add_triangle(
                (f[i] + dx, f[i + 1] + dy, f[i + 2] + dz),
                (f[i + 3] + dx, f[i + 4] + dy, f[i + 5] + dz),
                (f[i + 6] + dx, f[i + 7] + dy, f[i + 8] + dz),
            )
        cursor_x += w + spacing
    goat.mesh.submit(combined, combined.name)


def _handle_import(filename, data_bytes, parser):
    mesh = parser(filename, data_bytes)
    vals = goat.ui.values("model_loader")
    if vals.get("multi_plate"):
        _PLATE_MESHES.append(mesh)
        _submit_plate(float(vals.get("spacing", 6.0)))
        goat.toast("Plate: " + str(len(_PLATE_MESHES)) + " models")
    else:
        _PLATE_MESHES.clear()
        _PLATE_MESHES.append(mesh)
        goat.mesh.submit(mesh, filename)
        goat.toast("Loaded " + filename + " (" + str(mesh.triangle_count()) + " tris)")


@goat.ui.action("clear_plate", label="Clear Plate")
def clear_plate(_vals):
    _PLATE_MESHES.clear()
    goat.toast("Plate cleared")


goat.mesh.register_importer(".stl", lambda fn, b: _handle_import(fn, b, _parse_stl_bytes))
goat.mesh.register_importer(".3mf", lambda fn, b: _handle_import(fn, b, _parse_3mf_bytes))
