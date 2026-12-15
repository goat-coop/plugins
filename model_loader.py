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


def _list_3mf_entries(data):
    """Return {normalized_path: (method, payload_off, comp_size)} for .model and model_settings.config."""
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 22 > len(data):
        raise ValueError("Invalid 3MF: missing ZIP central directory")
    total_entries = struct.unpack_from("<H", data, eocd + 10)[0]
    cd_offset = struct.unpack_from("<I", data, eocd + 16)[0]
    models = {}
    settings_entry = None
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
        low = name.lower()
        if low.endswith(".model"):
            models["/" + name.lstrip("/")] = (method, payload_off, comp_size)
        elif low.endswith("model_settings.config"):
            settings_entry = (method, payload_off, comp_size)
    if not models:
        raise ValueError("Invalid 3MF: no .model XML found")
    return models, settings_entry


def _read_bambu_part_extruders(data, settings_entry):
    """Parse Metadata/model_settings.config into {(object_id, part_id): 0-based tool}."""
    if not settings_entry:
        return {}
    chunks = []
    with _open_model_entry(data, settings_entry) as s:
        while True:
            c = s.read(16384)
            if not c:
                break
            chunks.append(c)
    xml = b"".join(chunks).decode("utf-8", "ignore")
    part_tools = {}
    cur_obj = None
    cur_part = None
    for raw_line in xml.splitlines():
        s = raw_line.strip()
        if s.startswith("<object "):
            cur_obj = _attr(s, "id")
            cur_part = None
        elif s.startswith("</object>"):
            cur_obj = None
        elif s.startswith("<part "):
            cur_part = _attr(s, "id")
        elif s.startswith("</part>"):
            cur_part = None
        elif s.startswith("<metadata ") and cur_obj is not None and cur_part is not None:
            if _attr(s, "key") == "extruder":
                val = _attr(s, "value")
                if val and val.isdigit():
                    part_tools[(cur_obj, cur_part)] = max(0, min(7, int(val) - 1))
    return part_tools


def _open_model_entry(data, entry):
    method, payload_off, comp_size = entry
    comp = memoryview(data)[payload_off:payload_off + comp_size]
    if method == 0:
        return io.BytesIO(comp)
    if method == 8:
        return deflate.DeflateIO(io.BytesIO(comp), deflate.RAW, 15)
    raise ValueError("Unsupported 3MF compression method: " + str(method))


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


def _parse_single_model_stream(data, entry, model_path):
    """Stream-parse one .model file into (objects, components, items)."""
    objects = {}
    components = {}
    items = []
    cur_obj_id = None
    cur_verts = None
    cur_tris = None
    with _open_model_entry(data, entry) as stream:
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
                            if cur_verts and cur_tris:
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
                    elif tag.startswith("component ") and cur_obj_id is not None:
                        cpath = _attr(tag, "p:path") or _attr(tag, "path") or model_path
                        cpath = "/" + cpath.lstrip("/")
                        coid = _attr(tag, "objectid")
                        tf = _attr(tag, "transform")
                        mat = [float(x) for x in tf.split()] if tf else None
                        if mat and len(mat) != 12:
                            mat = None
                        if coid:
                            components.setdefault(cur_obj_id, []).append((cpath, coid, mat))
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
    return objects, components, items


def _mul_3mf_mat(a, b):
    if a is None:
        return b
    if b is None:
        return a
    # 3MF 3x4 column-major-basis affine: [m0 m1 m2 m3 m4 m5 m6 m7 m8 tx ty tz]
    return [
        a[0]*b[0] + a[3]*b[1] + a[6]*b[2],
        a[1]*b[0] + a[4]*b[1] + a[7]*b[2],
        a[2]*b[0] + a[5]*b[1] + a[8]*b[2],
        a[0]*b[3] + a[3]*b[4] + a[6]*b[5],
        a[1]*b[3] + a[4]*b[4] + a[7]*b[5],
        a[2]*b[3] + a[5]*b[4] + a[8]*b[5],
        a[0]*b[6] + a[3]*b[7] + a[6]*b[8],
        a[1]*b[6] + a[4]*b[7] + a[7]*b[8],
        a[2]*b[6] + a[5]*b[7] + a[8]*b[8],
        a[0]*b[9] + a[3]*b[10] + a[6]*b[11] + a[9],
        a[1]*b[9] + a[4]*b[10] + a[7]*b[11] + a[10],
        a[2]*b[9] + a[5]*b[10] + a[8]*b[11] + a[11],
    ]


def _parse_3mf_bytes(filename, data_bytes):
    models, settings_entry = _list_3mf_entries(data_bytes)
    part_tools = _read_bambu_part_extruders(data_bytes, settings_entry)
    root_path = "/3D/3dmodel.model"
    if root_path not in models:
        for p in models:
            if p.lower() == "/3d/3dmodel.model":
                root_path = p
                break
        else:
            root_path = next(iter(models))

    parsed = {}
    def get_model(path):
        if path not in parsed:
            parsed[path] = _parse_single_model_stream(data_bytes, models[path], path)
        return parsed[path]

    root_objs, root_comps, root_items = get_model(root_path)
    resolved = []
    targets = [(oid, None) for oid in list(root_objs) + list(root_comps)] if not root_items else root_items
    for oid, item_mat in targets:
        if oid in root_objs:
            resolved.append((root_path, oid, item_mat, part_tools.get((oid, oid), 0)))
        elif oid in root_comps:
            for cpath, coid, cmat in root_comps[oid]:
                if cpath in models:
                    tool = part_tools.get((oid, coid), 0)
                    resolved.append((cpath, coid, _mul_3mf_mat(item_mat, cmat), tool))

    total_tris = 0
    has_multi_tool = False
    for path, oid, _, tool in resolved:
        objs, _, _ = get_model(path)
        if oid in objs:
            total_tris += len(objs[oid][1]) // 3
            if tool != 0:
                has_multi_tool = True
    if total_tris == 0:
        raise ValueError("3MF contained no triangles")

    out = goat.mesh.Mesh(filename)
    floats = array.array("f", bytearray(total_tris * 36))
    out._floats = floats
    tools = bytearray(total_tris) if has_multi_tool else None
    out._tools = tools
    fi = 0
    ti = 0
    for path, oid, mat, tool in resolved:
        objs, _, _ = get_model(path)
        if oid not in objs:
            continue
        verts, tris = objs[oid]
        if mat is not None:
            m0, m1, m2, m3, m4, m5, m6, m7, m8, m9, m10, m11 = mat
            tverts = array.array("f", bytearray(len(verts) * 4))
            for k in range(0, len(verts), 3):
                vx, vy, vz = verts[k], verts[k + 1], verts[k + 2]
                tverts[k] = m0 * vx + m3 * vy + m6 * vz + m9
                tverts[k + 1] = m1 * vx + m4 * vy + m7 * vz + m10
                tverts[k + 2] = m2 * vx + m5 * vy + m8 * vz + m11
            verts = tverts
        for j in range(0, len(tris), 3):
            a = tris[j] * 3
            b = tris[j + 1] * 3
            c = tris[j + 2] * 3
            floats[fi] = verts[a]; floats[fi + 1] = verts[a + 1]; floats[fi + 2] = verts[a + 2]
            floats[fi + 3] = verts[b]; floats[fi + 4] = verts[b + 1]; floats[fi + 5] = verts[b + 2]
            floats[fi + 6] = verts[c]; floats[fi + 7] = verts[c + 1]; floats[fi + 8] = verts[c + 2]
            fi += 9
            if tools is not None:
                tools[ti] = tool
                ti += 1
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
        tools = getattr(mesh, "_tools", None)
        goat.mesh.submit(mesh, filename, tools=tools)
        extra = " (multi-extruder)" if tools is not None else ""
        goat.toast("Loaded " + filename + " (" + str(mesh.triangle_count()) + " tris)" + extra)


def clear_plate(_vals):
    _PLATE_MESHES.clear()
    goat.toast("Plate cleared")


goat.ui.button("clear_plate", "Clear Plate", clear_plate)


goat.mesh.register_importer(".stl", lambda fn, b: _handle_import(fn, b, _parse_stl_bytes))
goat.mesh.register_importer(".3mf", lambda fn, b: _handle_import(fn, b, _parse_3mf_bytes))
