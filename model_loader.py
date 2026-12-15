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


def _open_3mf_model_stream(data):
    """Find the .model entry in a 3MF ZIP and return (stream, close_fn) without buffering."""
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 22 > len(data):
        raise ValueError("Invalid 3MF: missing ZIP central directory")
    total_entries = struct.unpack_from("<H", data, eocd + 10)[0]
    cd_offset = struct.unpack_from("<I", data, eocd + 16)[0]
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
        if not name.lower().endswith(".model"):
            continue
        if lfh_off + 30 > len(data) or data[lfh_off:lfh_off + 4] != b"PK\x03\x04":
            continue
        lf_name_len, lf_extra_len = struct.unpack_from("<HH", data, lfh_off + 26)
        payload_off = lfh_off + 30 + lf_name_len + lf_extra_len
        comp = memoryview(data)[payload_off:payload_off + comp_size]
        if method == 0:
            return io.BytesIO(comp)
        if method == 8:
            return deflate.DeflateIO(io.BytesIO(comp), deflate.RAW, 15)
        raise ValueError("Unsupported 3MF compression method: " + str(method))
    raise ValueError("Invalid 3MF: no .model XML found")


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
    objects = {}
    items = []
    cur_obj_id = None
    cur_verts = None
    cur_tris = None
    with _open_3mf_model_stream(data_bytes) as stream:
        carry = ""
        chunk_n = 0
        while True:
            chunk = stream.read(65536)
            if not chunk:
                lines = [carry] if carry else []
                carry = ""
            else:
                text = carry + chunk.decode("utf-8", "ignore")
                lines = text.split("\n")
                carry = lines.pop()
                del text
            for s_line in lines:
                s_line = s_line.strip()
                if not s_line:
                    continue
                parts = [s_line] if s_line.count("<") <= 1 else s_line.split("<")
                for raw_tag in parts:
                    s = raw_tag.lstrip("<").strip()
                    if not s or s[0] in ("?", "!"):
                        continue
                    gt = s.find(">")
                    tag = s[:gt].strip() if gt >= 0 else s
                    if not tag:
                        continue
                    if tag[0] == "/":
                        if tag == "/object" and cur_obj_id is not None:
                            objects[cur_obj_id] = (cur_verts, cur_tris)
                            cur_obj_id = None
                        continue
                    if tag.startswith("vertex "):
                        if cur_verts is not None:
                            p = tag.split('"')
                            if len(p) >= 6 and p[0].endswith("x=") and p[2].strip().endswith("y=") and p[4].strip().endswith("z="):
                                cur_verts.append(float(p[1]))
                                cur_verts.append(float(p[3]))
                                cur_verts.append(float(p[5]))
                            else:
                                cur_verts.append(float(_attr(tag, "x") or 0.0))
                                cur_verts.append(float(_attr(tag, "y") or 0.0))
                                cur_verts.append(float(_attr(tag, "z") or 0.0))
                    elif tag.startswith("triangle "):
                        if cur_tris is not None:
                            p = tag.split('"')
                            if len(p) >= 6 and p[0].endswith("v1=") and p[2].strip().endswith("v2=") and p[4].strip().endswith("v3="):
                                cur_tris.append(int(p[1]))
                                cur_tris.append(int(p[3]))
                                cur_tris.append(int(p[5]))
                            else:
                                cur_tris.append(int(_attr(tag, "v1") or 0))
                                cur_tris.append(int(_attr(tag, "v2") or 0))
                                cur_tris.append(int(_attr(tag, "v3") or 0))
                    elif tag.startswith("object "):
                        cur_obj_id = _attr(tag, "id")
                        cur_verts = array.array("f")
                        cur_tris = array.array("I")
                    elif tag.startswith("item "):
                        oid = _attr(tag, "objectid")
                        tf = _attr(tag, "transform")
                        mat = [float(x) for x in tf.split()] if tf else None
                        if mat and len(mat) != 12:
                            mat = None
                        if oid:
                            items.append((oid, mat))
            del lines
            chunk_n += 1
            if (chunk_n & 15) == 0:
                gc.collect()
            if not chunk:
                break

    gc.collect()

    out = goat.mesh.Mesh(filename)
    targets = [(oid, None) for oid in list(objects)] if not items else items
    total_tris = sum(len(objects[oid][1]) // 3 for oid, _ in targets if oid in objects)
    if total_tris == 0:
        raise ValueError("3MF contained no triangles")
    floats = array.array("f", bytearray(total_tris * 36))
    out._floats = floats
    fi = 0
    for oid, mat in targets:
        if oid not in objects:
            continue
        verts, tris = objects[oid]
        if mat is None:
            for j in range(0, len(tris), 3):
                a = tris[j] * 3
                b = tris[j + 1] * 3
                c = tris[j + 2] * 3
                floats[fi] = verts[a]; floats[fi + 1] = verts[a + 1]; floats[fi + 2] = verts[a + 2]
                floats[fi + 3] = verts[b]; floats[fi + 4] = verts[b + 1]; floats[fi + 5] = verts[b + 2]
                floats[fi + 6] = verts[c]; floats[fi + 7] = verts[c + 1]; floats[fi + 8] = verts[c + 2]
                fi += 9
        else:
            for j in range(0, len(tris), 3):
                for k in (tris[j] * 3, tris[j + 1] * 3, tris[j + 2] * 3):
                    vx, vy, vz = _apply_3mf_transform((verts[k], verts[k + 1], verts[k + 2]), mat)
                    floats[fi] = vx; floats[fi + 1] = vy; floats[fi + 2] = vz
                    fi += 3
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


def clear_plate(_vals):
    _PLATE_MESHES.clear()
    goat.toast("Plate cleared")


goat.ui.button("clear_plate", "Clear Plate", clear_plate)


goat.mesh.register_importer(".stl", lambda fn, b: _handle_import(fn, b, _parse_stl_bytes))
goat.mesh.register_importer(".3mf", lambda fn, b: _handle_import(fn, b, _parse_3mf_bytes))
