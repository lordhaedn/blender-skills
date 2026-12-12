"""Mesh/asset QA: z-fighting, detached parts, normals, topology, transforms, UVs, weights, materials
(faces on empty slots, unused slots, missing texture files, data maps set to sRGB).

Pass the objects of ONE asset (they are checked together: islands far from all others = floating).
Usage:
  blender -b f.blend -P qa_check.py -- [--objects A B] [--profile game|render|print|roblox]
      [--eps 0.001] [--tol 0.002] [--no-modifiers] [--max-tris 300000] [--uv-sample 10000]
  Blender Lab MCP (execute_blender_code): import qa_check; result = qa_check.run(objects=["Chair"], profile="game")
Returns {"pass": bool, "errors": [...], "warnings": [...], "objects": {name: metrics}}.
"""
import math
import os
import sys
from collections import Counter

import bmesh
import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree
from mathutils.kdtree import KDTree

sys.path.insert(0, os.path.dirname(__file__))
import _bpyx as bx  # noqa: E402

# check -> severity per profile ("e" error, "w" warning, None skip)
PROFILES = {
    #               zfight floating inverted inconsist nonmanif boundary degen dupes ngons scale uv  weights materials
    "game":   dict(zf="e", fl="e", inv="e", inc="e", nm="w", bd=None, dg="e", dup="w", ng="w", sc="e", uv="e", wt="e", mt="e"),
    "render": dict(zf="e", fl="e", inv="w", inc="w", nm=None, bd=None, dg="w", dup="w", ng=None, sc="w", uv="w", wt="w", mt="e"),
    "print":  dict(zf="e", fl="e", inv="e", inc="e", nm="e", bd="e", dg="e", dup="e", ng=None, sc="w", uv=None, wt=None, mt=None),
    "roblox": dict(zf="e", fl="e", inv="e", inc="e", nm="e", bd="e", dg="e", dup="w", ng="e", sc="e", uv="e", wt="e", mt="e"),
}
TRI_LIMIT = {"roblox": 20000}


DATA_INPUTS = {"Roughness", "Metallic", "Normal", "Alpha", "Specular IOR Level", "Coat Weight", "Coat Roughness",
               "Transmission Weight", "Subsurface Weight", "Anisotropic", "Sheen Weight", "IOR"}
DATA_NODES = {"NORMAL_MAP", "BUMP", "DISPLACEMENT", "VECTOR_DISPLACEMENT"}


def _feeds(sock, depth=4):
    """(node type, input name) pairs a socket reaches through up to `depth` nodes."""
    out = set()
    for lk in sock.links:
        n = lk.to_node
        out.add((n.type, lk.to_socket.name))
        if depth and n.type not in DATA_NODES and n.type != "BSDF_PRINCIPLED":
            for o in n.outputs:
                out |= _feeds(o, depth - 1)
    return out


def _material_issues(ob):
    """[(severity_is_error, message)] for slots, faces and image textures."""
    me, slots, out = ob.data, ob.material_slots, []
    if not me.polygons:
        return out
    idx = [0] * len(me.polygons)
    me.polygons.foreach_get("material_index", idx)
    used = set(idx)
    bad = sorted(i for i in used if i >= len(slots) or slots[i].material is None)
    if bad or not slots:
        out.append((True, f"{ob.name}: faces use empty/missing material slot(s) {bad or [0]} (grey in engines)"))
    unused = [s.name or str(i) for i, s in enumerate(slots) if i not in used]
    if unused:
        out.append((False, f"{ob.name}: unused material slot(s) {unused} (extra draw calls in some exporters)"))
    for i in sorted(used):
        mat = slots[i].material if i < len(slots) else None
        if mat is None or not mat.node_tree:
            continue
        for n in mat.node_tree.nodes:
            if n.type != "TEX_IMAGE":
                continue
            img = n.image
            if img is None:
                if n.outputs["Color"].is_linked or n.outputs["Alpha"].is_linked:
                    out.append((False, f"{mat.name}: image node {n.name!r} has no image"))
                continue
            if img.source == "FILE" and not img.packed_file and not os.path.isfile(
                    bpy.path.abspath(img.filepath, library=img.library)):
                out.append((True, f"{mat.name}: missing texture file {img.filepath!r}"))
            reach = _feeds(n.outputs["Color"])
            data_use = sorted({s for t, s in reach if t == "BSDF_PRINCIPLED" and s in DATA_INPUTS}
                              | {t.lower() for t, _s in reach if t in DATA_NODES})
            if data_use and not img.colorspace_settings.is_data:
                out.append((True, f"{mat.name}: {img.name} feeds {data_use} but is {img.colorspace_settings.name} "
                                  "(must be Non-Color)"))
            if img.colorspace_settings.is_data and ("BSDF_PRINCIPLED", "Base Color") in reach:
                out.append((False, f"{mat.name}: {img.name} is Non-Color but drives Base Color (looks washed out)"))
    return out


def _mesh_world(ob, use_mods):
    """bmesh of the (evaluated) object in world space, triangulated in place by the caller."""
    bm = bmesh.new()
    if use_mods:
        dg = bpy.context.evaluated_depsgraph_get()
        bm.from_object(ob, dg)
    else:
        bm.from_mesh(ob.data)
    bm.transform(ob.matrix_world)
    if ob.matrix_world.determinant() < 0:  # mirrored: Blender (and exporters) flip winding back
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    return bm


def _islands(bm):
    parent = list(range(len(bm.verts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for e in bm.edges:
        a, b = find(e.verts[0].index), find(e.verts[1].index)
        if a != b:
            parent[a] = b
    roots = [find(i) for i in range(len(bm.verts))]
    remap = {r: n for n, r in enumerate(dict.fromkeys(roots))}
    return [remap[r] for r in roots]


def _point_in_tri_scalars(a, b, c, p, n):
    """Inclusive edge point-in-triangle test on Python floats (same -1e-9 epsilon)."""
    ax, ay, az = a
    bx, by, bz = b
    cx, cy, cz = c
    px, py, pz = p
    nx, ny, nz = n
    ux, uy, uz = bx - ax, by - ay, bz - az
    vx, vy, vz = px - ax, py - ay, pz - az
    if (uy * vz - uz * vy) * nx + (uz * vx - ux * vz) * ny + (ux * vy - uy * vx) * nz < -1e-9:
        return False
    ux, uy, uz = cx - bx, cy - by, cz - bz
    vx, vy, vz = px - bx, py - by, pz - bz
    if (uy * vz - uz * vy) * nx + (uz * vx - ux * vz) * ny + (ux * vy - uy * vx) * nz < -1e-9:
        return False
    ux, uy, uz = ax - cx, ay - cy, az - cz
    vx, vy, vz = px - cx, py - cy, pz - cz
    return (uy * vz - uz * vy) * nx + (uz * vx - ux * vz) * ny + (ux * vy - uy * vx) * nz >= -1e-9


def _uv_raster(uv, starts, totals, area2, sample, n=128):
    """Sampled 128x128 owner/overlap raster; returns owner, over and the maintained counts."""
    # coarse raster: a cell is used when its centre lies in a face, overlapped when in 2+ faces.
    # Fixed-size arrays: memory does not grow with faces stacked on the same cells.
    owner = np.full((n, n), -1, dtype=np.int64)
    over = np.zeros((n, n), dtype=bool)
    centers = (np.arange(n) + .5) / n
    total_cells = n * n
    assigned = overlap = 0
    step = 1 if sample <= 0 else max(1, len(area2) // max(1, sample))  # sample huge meshes
    for pi in range(0, len(area2), step):
        if abs(area2[pi]) < 1e-12:
            continue
        lo = int(starts[pi])
        pts = uv[lo:lo + int(totals[pi])]          # (k, 2), same data as the OOB/area pass
        xs, ys = pts[:, 0], pts[:, 1]
        x0, x1 = max(0, int(xs.min() * n)), min(n, int(xs.max() * n) + 1)
        y0, y1 = max(0, int(ys.min() * n)), min(n, int(ys.max() * n) + 1)
        if x0 >= x1 or y0 >= y1:
            continue
        cx = centers[x0:x1][:, None]               # x along axis 0, like the old ij meshgrid
        cy = centers[y0:y1][None, :]               # y along axis 1
        inside = np.zeros((x1 - x0, y1 - y0), dtype=bool)
        ax, ay = pts[0]
        for i in range(1, len(pts) - 1):           # fan triangles
            bx_, by_ = pts[i]
            cx2, cy2 = pts[i + 1]
            d0 = (bx_ - ax) * (cy - ay) - (by_ - ay) * (cx - ax)
            d1 = (cx2 - bx_) * (cy - by_) - (cy2 - by_) * (cx - bx_)
            d2 = (ax - cx2) * (cy - cy2) - (ay - cy2) * (cx - cx2)
            inside |= (((d0 >= 0) & (d1 >= 0) & (d2 >= 0))
                       | ((d0 <= 0) & (d1 <= 0) & (d2 <= 0)))
        win, ov = owner[x0:x1, y0:y1], over[x0:x1, y0:y1]   # views
        new_owner = inside & (win < 0)
        new_over = inside & (win >= 0) & (win != pi) & ~ov
        assigned += int(new_owner.sum())
        overlap += int(new_over.sum())
        ov |= new_over
        win[new_owner] = pi
        if assigned == total_cells and overlap == total_cells:
            break                                  # every cell assigned and overlapped already
    return owner, over, assigned, overlap


def _uv_stats(ob, sample=10000):
    me = ob.data
    if not me.uv_layers:
        return {"uv_maps": 0}
    uv_layer = me.uv_layers.active
    nloops = len(me.loops)
    uv = np.empty(nloops * 2, np.float64)
    uv_layer.data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    outside = (uv < -1e-4) | (uv > 1.0001)
    oob = int(np.count_nonzero(outside.any(axis=1))) if nloops else 0
    starts, totals = bx.uv_loop_ranges(me)
    area2 = bx.uv_area2(me, uv_layer, uv, (starts, totals))
    zero = int(np.count_nonzero(np.abs(area2) < 1e-12))
    n = 128
    _owner, _over, assigned, overlap = _uv_raster(uv, starts, totals, area2, sample, n)
    return {"uv_maps": len(me.uv_layers), "uv_oob_pct": round(100 * oob / max(nloops, 1), 2),
            "uv_zero_area_faces": zero, "uv_overlap_pct": round(100 * overlap / max(assigned, 1), 2),
            "uv_coverage_pct": round(100 * assigned / n / n, 1)}


def run(objects=None, profile="game", eps=0.001, tol=0.002, no_modifiers=False, max_tris=300000,
        uv=True, uv_sample=10000, **_):
    bx.object_mode()
    sev = PROFILES[profile]
    obs = [o for o in bx.objects(objects) if o.type == "MESH"]
    if not obs:
        raise ValueError("no mesh objects to check")
    if uv_sample < 0:
        raise ValueError("--uv-sample must be zero (raster every face) or positive")
    errors, warnings, per = [], [], {}

    def flag(key, msg):
        s = sev.get(key)
        if s == "e":
            errors.append(msg)
        elif s == "w":
            warnings.append(msg)

    # ---- gather world-space triangles of all objects --------------------------------
    blocks = []                              # per object: (verts, tris, normals, obj_ids, island_ids)
    island_info: dict[int, dict] = {}        # gid -> dict(ob, verts, tris, bbox)
    gid_base = 0
    base_v = 0
    min_z = math.inf
    for oi, ob in enumerate(obs):
        bm = _mesh_world(ob, not no_modifiers)
        m = {}
        isl = _islands(bm)
        isl_np = np.asarray(isl, np.int32)
        n_isl = int(isl_np.max()) + 1 if len(isl_np) else 0
        nv = len(bm.verts)
        verts_np = np.fromiter((c for v in bm.verts for c in v.co),
                               dtype=np.float64, count=nv * 3).reshape(-1, 3)
        if nv:
            min_z = min(min_z, float(verts_np[:, 2].min()))
        # topology
        ecount = Counter(len(e.link_faces) for e in bm.edges)
        m["verts"], m["faces"] = len(bm.verts), len(bm.faces)
        m["tris"] = sum(len(f.verts) - 2 for f in bm.faces)
        m["ngons"] = sum(1 for f in bm.faces if len(f.verts) > 4)
        m["boundary_edges"] = ecount.get(1, 0)
        m["nonmanifold_edges"] = sum(c for k, c in ecount.items() if k > 2)
        m["wire_edges"] = ecount.get(0, 0)
        m["loose_verts"] = sum(1 for v in bm.verts if not v.link_edges)
        m["degenerate_faces"] = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
        m["zero_length_edges"] = sum(1 for e in bm.edges if e.calc_length() < 1e-7)
        # The largest per-object Python temporary: one key per directed loop. Released below.
        directed = Counter((loop.vert.index, loop.link_loop_next.vert.index) for f in bm.faces for loop in f.loops)
        m["inconsistent_normals_edges"] = sum(1 for k, c in directed.items() if c > 1)
        kd = KDTree(len(bm.verts))
        for v in bm.verts:
            kd.insert(v.co, v.index)
        kd.balance()
        parent = list(range(len(bm.verts)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        for v in bm.verts:
            for _co, idx, _dist in kd.find_range(v.co, 1e-5):
                if idx > v.index:
                    ra, rb = find(v.index), find(idx)
                    if ra != rb:
                        parent[ra] = rb
        clusters = Counter(find(i) for i in range(len(bm.verts)))
        m["duplicate_verts"] = sum(c - 1 for c in clusters.values() if c > 1)
        m["islands"] = n_isl
        # closed flags, island reference point and bboxes (all before triangulation)
        closed_np = np.ones(n_isl, dtype=bool)
        for e in bm.edges:
            if len(e.link_faces) != 2:
                closed_np[isl[e.verts[0].index]] = False
        ref = np.zeros((n_isl, 3), np.float64)
        seen = np.zeros(n_isl, dtype=bool)
        for v in bm.verts:
            g = isl[v.index]
            if not seen[g]:
                ref[g] = v.co
                seen[g] = True
        if nv:
            order = np.argsort(isl_np, kind="stable")
            for group in np.split(order, np.flatnonzero(np.diff(isl_np[order])) + 1):
                g = int(isl_np[group[0]])
                pts = verts_np[group]
                lo, hi = pts.min(0), pts.max(0)
                island_info[gid_base + g] = {
                    "ob": ob.name, "verts": (base_v + group).astype(np.int32),
                    "center": ((lo + hi) / 2).tolist(), "size": float(np.linalg.norm(hi - lo)),
                    "closed": bool(closed_np[g]), "tris": []}
            del order
        # triangulate in place: the n-gon metrics above are already recorded
        bmesh.ops.triangulate(bm, faces=bm.faces[:])
        bm.faces.ensure_lookup_table()
        bm.normal_update()
        ntri = len(bm.faces)
        tri_np = np.fromiter((v.index for f in bm.faces for v in f.verts),
                             dtype=np.int32, count=ntri * 3).reshape(-1, 3)
        normals_np = np.fromiter((c for f in bm.faces for c in f.normal),
                                 dtype=np.float32, count=ntri * 3).reshape(-1, 3)
        island_ids_np = np.fromiter((gid_base + isl[f.verts[0].index] for f in bm.faces),
                                    dtype=np.int32, count=ntri)
        # Signed volume about a point of the island itself. About the world origin,
        # cancellation turns small parts far from it (3 mm parts 2 m out) "inside out".
        g_local = island_ids_np - gid_base
        va = verts_np[tri_np[:, 0]] - ref[g_local]
        vb = verts_np[tri_np[:, 1]] - ref[g_local]
        vc = verts_np[tri_np[:, 2]] - ref[g_local]
        vol = np.bincount(g_local, weights=np.einsum("ij,ij->i", va, np.cross(vb, vc)) / 6.0,
                          minlength=n_isl)
        m["inside_out_islands"] = int(np.count_nonzero(closed_np & (vol < -1e-9)))
        tri_np += base_v
        blocks.append((verts_np, tri_np, normals_np, np.full(ntri, oi, np.int32), island_ids_np))
        base_v += nv
        gid_base += n_isl
        # release the large per-object temporaries before the remaining checks
        del directed, clusters, ecount, kd
        del isl, isl_np, ref, closed_np, g_local, va, vb, vc, vol
        # transforms
        s = ob.scale
        m["scale"] = bx.r(tuple(s), 3)
        if any(abs(x - 1) > 1e-4 for x in s):
            flag("sc", f"{ob.name}: unapplied scale {m['scale']}")
        if s.x * s.y * s.z < 0:
            errors.append(f"{ob.name}: negative scale (flips normals on export)")
        # materials
        m["materials"] = len(ob.material_slots)
        for is_err, msg in _material_issues(ob):
            if is_err:
                flag("mt", msg)
            else:
                warnings.append(msg)
        # weights
        arm_mod = next((md for md in ob.modifiers if md.type == "ARMATURE" and md.object), None)
        if arm_mod and arm_mod.use_vertex_groups and not arm_mod.use_bone_envelopes:
            deform = {b.name for b in arm_mod.object.data.bones if b.use_deform}
            gidx = {g.index for g in ob.vertex_groups if g.name in deform}
            unweighted = over4 = 0
            for v in ob.data.vertices:
                ws = [g for g in v.groups if g.group in gidx and g.weight > 1e-4]
                unweighted += not ws
                over4 += len(ws) > 4
            m["unweighted_verts"], m["verts_over_4_influences"] = unweighted, over4
            if unweighted:
                flag("wt", f"{ob.name}: {unweighted} verts with no deform weights")
            if over4:
                flag("wt", f"{ob.name}: {over4} verts with >4 bone influences")
        # uv
        if uv:
            m.update(_uv_stats(ob, uv_sample))
            if m["uv_maps"] == 0:
                flag("uv", f"{ob.name}: no UV map")
            else:
                if profile == "roblox" and m["uv_maps"] != 1:
                    flag("uv", f"{ob.name}: expected one UV set, found {m['uv_maps']}")
                if m["uv_zero_area_faces"]:
                    flag("uv", f"{ob.name}: {m['uv_zero_area_faces']} zero-area UV faces")
                if m["uv_oob_pct"] > 0 and profile in ("roblox",):
                    flag("uv", f"{ob.name}: {m['uv_oob_pct']}% UVs outside 0-1")
                if m["uv_overlap_pct"] > 5:
                    warnings.append(f"{ob.name}: ~{m['uv_overlap_pct']}% UV overlap "
                                    "(ok only if mirrored/stacked on purpose; bakes break)")
        bm.free()
        # flags
        if not m["faces"]:
            errors.append(f"{ob.name}: mesh has no faces")
        if m["inside_out_islands"]:
            flag("inv", f"{ob.name}: {m['inside_out_islands']} closed parts with normals pointing inward")
        if m["inconsistent_normals_edges"]:
            flag("inc", f"{ob.name}: {m['inconsistent_normals_edges']} edges with inconsistent face winding")
        if m["nonmanifold_edges"] or m["wire_edges"]:
            flag("nm", f"{ob.name}: non-manifold edges={m['nonmanifold_edges']} wire={m['wire_edges']}")
        if m["boundary_edges"]:
            flag("bd", f"{ob.name}: {m['boundary_edges']} open boundary edges (not watertight)")
        if m["degenerate_faces"] or m["zero_length_edges"]:
            flag("dg", f"{ob.name}: degenerate faces={m['degenerate_faces']} zero-len edges={m['zero_length_edges']}")
        if m["duplicate_verts"] or m["loose_verts"]:
            flag("dup", f"{ob.name}: duplicate verts={m['duplicate_verts']} loose verts={m['loose_verts']}")
        if m["ngons"]:
            flag("ng", f"{ob.name}: {m['ngons']} n-gons")
        lim = TRI_LIMIT.get(profile)
        if lim and m["tris"] > lim:
            errors.append(f"{ob.name}: {m['tris']} tris > {profile} limit {lim}")
        per[ob.name] = m

    if blocks:
        verts = np.concatenate([blk[0] for blk in blocks])
        tris = np.concatenate([blk[1] for blk in blocks])
        normals = np.concatenate([blk[2] for blk in blocks])
        obj_ids = np.concatenate([blk[3] for blk in blocks])
        island_ids = np.concatenate([blk[4] for blk in blocks])
    else:
        verts = np.zeros((0, 3), np.float64)
        tris = np.zeros((0, 3), np.int32)
        normals = np.zeros((0, 3), np.float32)
        obj_ids = np.zeros(0, np.int32)
        island_ids = np.zeros(0, np.int32)
    del blocks                                   # the concatenated arrays replace the per-object copies

    if len(tris) > max_tris:
        warnings.append(f"{len(tris)} tris > max_tris {max_tris}: z-fighting/floating checks skipped")
        return _result(errors, warnings, per, min_z, tol, [], [], [], skipped=["zfighting", "floating"])

    bvh = BVHTree.FromPolygons(verts, tris, epsilon=0.0)
    if len(island_ids):
        order = np.argsort(island_ids, kind="stable")
        for group in np.split(order, np.flatnonzero(np.diff(island_ids[order])) + 1):
            island_info[int(island_ids[group[0]])]["tris"] = group.astype(np.int32)

    # ---- z-fighting: parallel faces within eps whose areas overlap --------------------
    # Keep the exact four-sample search. Flat memoryviews give Python scalars without
    # retaining per-triangle lists or a sample-point cache; NumPy only precomputes the
    # normal lengths and evaluates the same float32 dot product as before.
    zf_pairs, contact_pairs = set(), set()
    norm_sq = np.einsum("ij,ij->i", normals, normals)
    find_range = bvh.find_nearest_range
    vf = memoryview(verts.ravel())
    tf = memoryview(tris.ravel())
    nf = memoryview(normals.ravel())
    for ti in range(len(tris)):
        if norm_sq[ti] < 0.25:               # same skip as the old n.length < 0.5
            continue
        i0, i1, i2 = tf[3 * ti], tf[3 * ti + 1], tf[3 * ti + 2]
        ax, ay, az = vf[3 * i0], vf[3 * i0 + 1], vf[3 * i0 + 2]
        bx_, by_, bz_ = vf[3 * i1], vf[3 * i1 + 1], vf[3 * i1 + 2]
        cx, cy, cz = vf[3 * i2], vf[3 * i2 + 1], vf[3 * i2 + 2]
        gx, gy, gz = (ax + bx_ + cx) / 3, (ay + by_ + cy) / 3, (az + bz_ + cz) / 3
        seen = set()
        for p in ((gx, gy, gz),
                  (gx + (ax - gx) * .6, gy + (ay - gy) * .6, gz + (az - gz) * .6),
                  (gx + (bx_ - gx) * .6, gy + (by_ - gy) * .6, gz + (bz_ - gz) * .6),
                  (gx + (cx - gx) * .6, gy + (cy - gy) * .6, gz + (cz - gz) * .6)):
            for _, _, tj, _ in find_range(p, eps):
                if tj is None or tj == ti or tj in seen:
                    continue
                seen.add(tj)
                j0, j1, j2 = tf[3 * tj], tf[3 * tj + 1], tf[3 * tj + 2]
                if (i0 == j0 or i0 == j1 or i0 == j2 or i1 == j0 or i1 == j1 or i1 == j2
                        or i2 == j0 or i2 == j1 or i2 == j2):
                    continue
                pair = (ti, tj) if ti < tj else (tj, ti)
                if pair in zf_pairs or pair in contact_pairs:
                    continue
                d = float(np.dot(normals[ti], normals[tj]))
                if abs(d) < 0.999:
                    continue
                n2x, n2y, n2z = nf[3 * tj], nf[3 * tj + 1], nf[3 * tj + 2]
                a2 = (vf[3 * j0], vf[3 * j0 + 1], vf[3 * j0 + 2])
                b2 = (vf[3 * j1], vf[3 * j1 + 1], vf[3 * j1 + 2])
                c2 = (vf[3 * j2], vf[3 * j2 + 1], vf[3 * j2 + 2])
                dp = (p[0] - a2[0]) * n2x + (p[1] - a2[1]) * n2y + (p[2] - a2[2]) * n2z
                q = (p[0] - n2x * dp, p[1] - n2y * dp, p[2] - n2z * dp)
                if _point_in_tri_scalars(a2, b2, c2, q, (n2x, n2y, n2z)):
                    (zf_pairs if d > 0 else contact_pairs).add(pair)
    del vf, tf, nf, norm_sq

    def _describe(pairs):
        out = Counter()
        for i, j in pairs:
            oa, ob_ = obs[obj_ids[i]].name, obs[obj_ids[j]].name
            out[f"{oa}<->{ob_}" if oa != ob_ else oa] += 1
        return [{"where": k, "tri_pairs": v} for k, v in out.most_common(20)]
    zf = _describe(zf_pairs)
    for z in zf:
        flag("zf", f"z-fighting: {z['where']} ({z['tri_pairs']} overlapping coplanar tri pairs)")
    contact = _describe(contact_pairs)
    for z in contact:
        warnings.append(f"hidden back-to-back faces: {z['where']} ({z['tri_pairs']} pairs) - delete to save tris")

    # ---- floating / detached islands ------------------------------------------------------
    floating, enclosed = [], []
    if len(island_info) > 1:
        tri_island = island_ids
        biggest = max(island_info, key=lambda g: island_info[g]["size"])
        for g, info in island_info.items():
            if g == biggest:
                continue
            touching = False
            vs = info["verts"]
            step = max(1, len(vs) // 400)
            for vi in vs[::step]:
                for _, _, tj, _ in bvh.find_nearest_range(verts[vi], tol):
                    if tj is not None and tri_island[tj] != g:
                        touching = True
                        break
                if touching:
                    break
            if not touching and len(info["tris"]):
                sub = BVHTree.FromPolygons(verts, tris[info["tris"]], epsilon=0.0)
                touching = any(tri_island[j] != g for _, j in sub.overlap(bvh))
            if touching:
                continue
            # inside another closed island? (eyes in a head, internal parts) -> parity ray test
            org, hits, d = info["center"], 0, Vector((0.137, 0.271, 0.953)).normalized()
            p = Vector(org)
            for _ in range(64):
                loc, _, tj, _ = bvh.ray_cast(p, d)
                if loc is None:
                    break
                if tri_island[tj] != g:
                    hits += 1
                p = loc + d * 1e-5
            rec = {"object": info["ob"], "island_verts": len(vs), "center": bx.r(tuple(info["center"]), 3)}
            (enclosed if hits % 2 == 1 else floating).append(rec)
    for f in floating:
        flag("fl", f"floating/detached part in {f['object']} ({f['island_verts']} verts at {f['center']})")
    if enclosed:
        warnings.append(f"{len(enclosed)} parts fully enclosed, not touching (eyes/internals?): "
                        f"{[e['object'] for e in enclosed][:5]}")
    return _result(errors, warnings, per, min_z, tol, zf, floating, contact, enclosed)


def _result(errors, warnings, per, min_z, tol, zf, floating, contact, enclosed=(), skipped=None):
    ground = None if min_z == math.inf else round(min_z, 4)
    if ground is not None and abs(ground) > max(tol, 1e-3):
        warnings.append(f"asset lowest point z={ground} (not resting on ground plane z=0)")
    return {"ok": True, "pass": not errors and not skipped, "errors": errors,
            "warnings": warnings, "skipped": skipped or [],
            "ground_z": ground, "zfighting": zf, "floating": floating,
            "back_to_back": contact, "enclosed": list(enclosed), "objects": per}


if __name__ == "__main__":
    p = bx.add_common(bx.parser(__doc__), save=False)
    p.add_argument("--profile", default="game", choices=list(PROFILES))
    p.add_argument("--eps", type=float, default=0.001, help="z-fight plane distance (m)")
    p.add_argument("--tol", type=float, default=0.002, help="contact tolerance for detached parts (m)")
    p.add_argument("--no-modifiers", action="store_true")
    p.add_argument("--max-tris", type=int, default=300000)
    p.add_argument("--uv-sample", type=int, default=10000,
                   help="rasterize at most this many faces for UV overlap (0 = every face)")
    p.add_argument("--no-uv", dest="uv", action="store_false")
    bx.cli(run, p)
