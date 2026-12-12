import os

import bmesh
import bpy
import fixtures as fx
import numpy as np
from mathutils import Matrix
from run_all import TMP, requires_gpu, skill_module


def _qa():
    return skill_module("blender-asset-qa", "qa_check")


def test_clean_cube_passes():
    c = fx.cube("SM_Box", location=(0, 0, 1))
    fx.unwrap(c)
    c.data.materials.append(bpy.data.materials.new("M_Box"))
    r = _qa().run(objects=["SM_Box"])
    assert r["pass"], r
    assert r["objects"]["SM_Box"]["tris"] == 12 and r["ground_z"] == 0


def test_detects_zfighting_between_objects_and_within_mesh():
    fx.zfight_pair()
    r = _qa().run(objects=["ZF_A", "ZF_B"], uv=False)
    assert any("ZF_A<->ZF_B" in z["where"] for z in r["zfighting"]), r["zfighting"]
    r = _qa().run(objects=["ZF_Self"], uv=False)
    assert any(z["where"] == "ZF_Self" for z in r["zfighting"]), r
    assert not r["pass"]


def test_slightly_offset_coplanar_is_zfighting_but_far_is_not():
    fx.plane("P1")
    fx.plane("P2", location=(0.3, 0, 0.0004))
    fx.plane("P3", location=(0, 0, 0.05))
    r = _qa().run(objects=["P1", "P2"], uv=False)
    assert r["zfighting"], r
    r = _qa().run(objects=["P1", "P3"], uv=False)
    assert not r["zfighting"], r


def test_detects_floating_parts_and_objects():
    fx.detached_part()
    r = _qa().run(objects=["Body", "Floater"], uv=False)
    objs = sorted(f["object"] for f in r["floating"])
    assert objs == ["Body", "Floater"], r["floating"]


def test_touching_parts_are_not_floating():
    fx.cube("Base", size=2, location=(0, 0, 1))
    fx.cube("Top", size=1, location=(0, 0, 2.5))   # rests exactly on Base
    fx.cube("Pierce", size=0.5, location=(1, 0, 1))  # intersects Base
    r = _qa().run(objects=["Base", "Top", "Pierce"], uv=False)
    assert not r["floating"], r["floating"]


def test_enclosed_part_is_not_floating():
    fx.uv_sphere("Head", radius=1, location=(0, 0, 1))
    fx.uv_sphere("Eye", radius=0.2, location=(0, -0.6, 1.2))
    r = _qa().run(objects=["Head", "Eye"], uv=False)
    assert not r["floating"] and r["enclosed"], r


def test_detects_inverted_and_inconsistent_normals_and_back_to_back():
    c = fx.cube("Inv", location=(0, 0, 1))
    bm = bmesh.new()
    bm.from_mesh(c.data)
    bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.to_mesh(c.data)
    bm.free()
    r = _qa().run(objects=["Inv"], uv=False)
    assert r["objects"]["Inv"]["inside_out_islands"] == 1
    d = fx.cube("Inc", location=(4, 0, 1))
    bm = bmesh.new()
    bm.from_mesh(d.data)
    bmesh.ops.reverse_faces(bm, faces=bm.faces[:1])
    bm.to_mesh(d.data)
    bm.free()
    r = _qa().run(objects=["Inc"], uv=False)
    assert r["objects"]["Inc"]["inconsistent_normals_edges"] == 4
    fx.cube("BB1", size=1, location=(10, 0, 0.5))
    fx.cube("BB2", size=1, location=(11, 0, 0.5))
    r = _qa().run(objects=["BB1", "BB2"], uv=False)
    assert r["back_to_back"] and not r["zfighting"], r


def test_small_part_far_from_origin_is_not_inside_out():
    # 3 mm joint spheres ~2.4 m out: origin-based float32 volume used to come out negative
    for k in range(12):
        fx.uv_sphere(f"Joint{k}", radius=0.003, segs=5, rings=4, location=(2.37 + 0.011 * k, 0.81, 0.97))
    r = _qa().run(objects=[f"Joint{k}" for k in range(12)], uv=False)
    assert sum(o["inside_out_islands"] for o in r["objects"].values()) == 0, r["objects"]


def test_stacked_uvs_are_overlap_and_stay_cheap():
    import time
    ob = fx.plane("Grid")
    bm = bmesh.new()
    bm.from_mesh(ob.data)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=59, use_grid_fill=True)   # 3600 quads
    bm.to_mesh(ob.data)
    bm.free()
    lay = ob.data.uv_layers.new(name="UVMap")   # per-face "reset" UVs: every quad covers 0-1
    for p in ob.data.polygons:
        for i, li in enumerate(p.loop_indices):
            lay.data[li].uv = ((0, 0), (1, 0), (1, 1), (0, 1))[i]
    t = time.time()
    m = _qa().run(objects=["Grid"])["objects"]["Grid"]
    assert m["uv_overlap_pct"] == 100.0 and m["uv_coverage_pct"] == 100.0, m
    assert time.time() - t < 60, time.time() - t


def test_all_zero_uvs_report_zero_area_and_still_run():
    ob = fx.cube("ZeroUV")
    lay = ob.data.uv_layers.new(name="UVMap")
    for item in lay.data:
        item.uv = (0.0, 0.0)
    r = _qa().run(objects=["ZeroUV"], max_tris=1)
    assert r["ok"], r
    assert r["objects"]["ZeroUV"]["uv_zero_area_faces"] == len(ob.data.polygons), r


def test_uv_oob_percentage_counts_loops_not_components():
    ob = fx.plane("OOB")
    lay = ob.data.uv_layers.new(name="UVMap")
    for item in lay.data:
        item.uv = (2.0, 2.0)
    m = _qa().run(objects=["OOB"], max_tris=1)["objects"]["OOB"]
    assert m["uv_oob_pct"] == 100.0, m


def test_roblox_profile_flags_open_mesh_and_ngons():
    p = fx.plane("Flat")
    r = _qa().run(objects=["Flat"], profile="roblox", uv=False)
    assert r["objects"]["Flat"]["boundary_edges"] == 4
    assert any("watertight" in error for error in r["errors"])
    assert p


def test_incomplete_qa_and_extra_roblox_uv_sets_fail_review():
    c = fx.unwrap(fx.cube("SM_Box", location=(0, 0, 1)))
    c.data.materials.append(bpy.data.materials.new("M_Box"))
    r = _qa().run(objects=[c.name], max_tris=1)
    assert r["ok"] and not r["pass"] and not r["errors"] and "zfighting" in r["skipped"], r
    c.data.uv_layers.new(name="Lightmap")
    r = _qa().run(objects=[c.name], profile="roblox")
    assert not r["pass"] and any("one UV set" in e for e in r["errors"]), r


def test_review_shots_renders_sheet():
    requires_gpu()
    fx.cube("SM_Box", location=(0, 0, 1))
    r = skill_module("blender-asset-qa", "review_shots").run(out=str(TMP / "qa.png"), res=128, mode="wire")
    assert os.path.getsize(r["sheet"]) > 1000 and len(r["views"]) == 4
    assert "QA_Cam" not in bpy.data.objects and len(bpy.data.objects) == 1
    rs = skill_module("blender-asset-qa", "review_shots")
    assert rs.run(out=str(TMP / "qa3.png"), res=64, views=["front", "right", "top"])["layout"] == "3x1"
    r = rs.run(out=str(TMP / "qa5.png"), res=64, views=["front", "right", "back", "left", "top"])
    assert r["layout"] == "3x2", r
    im = bpy.data.images.load(r["sheet"])
    px = im.pixels[:]
    bpy.data.images.remove(im)
    corner = px[(64 * 3 - 1) * 4:(64 * 3 - 1) * 4 + 3]  # bottom-right cell is the unused one
    assert max(corner) < 0.99, corner  # background, not white


def test_material_and_texture_delivery_checks():
    ob = fx.unwrap(fx.cube("Crate"))
    good, bad = bpy.data.materials.new("M_Good"), bpy.data.materials.new("M_Bad")
    ob.data.materials.append(good)
    ob.data.materials.append(bad)
    ob.data.materials.append(None)  # unused empty slot
    for p in ob.data.polygons:
        p.material_index = 0 if p.index < 3 else 1
    nt = bad.node_tree
    bsdf = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    rough = nt.nodes.new("ShaderNodeTexImage")
    rough.image = bpy.data.images.new("T_Crate_R", 8, 8)  # generated image, default sRGB
    nt.links.new(rough.outputs["Color"], bsdf.inputs["Roughness"])
    nrm, nmap = nt.nodes.new("ShaderNodeTexImage"), nt.nodes.new("ShaderNodeNormalMap")
    nrm.image = bpy.data.images.load(__file__)  # any existing file, then point it at a missing one
    nrm.image.filepath = "//textures/T_Crate_N_missing.png"
    nrm.image.colorspace_settings.is_data = True
    nt.links.new(nrm.outputs["Color"], nmap.inputs["Color"])
    nt.links.new(nmap.outputs["Normal"], bsdf.inputs["Normal"])
    qa = skill_module("blender-asset-qa", "qa_check")
    r = qa.run(objects=["Crate"])
    errs, warns = " | ".join(r["errors"]), " | ".join(r["warnings"])
    assert "T_Crate_R feeds ['Roughness'] but is sRGB" in errs, errs
    assert "missing texture file" in errs and "unused material slot" in warns, (errs, warns)
    rough.image.colorspace_settings.is_data = True
    nt.nodes.remove(nrm)
    ob.data.materials.pop(index=2)
    r = qa.run(objects=["Crate"])
    assert not any("M_" in e or "slot" in e for e in r["errors"] + r["warnings"]), r
    ob.data.polygons[0].material_index = 1
    ob.data.materials[1] = None
    r = qa.run(objects=["Crate"])
    assert any("empty/missing material slot" in e for e in r["errors"]), r["errors"]


def test_duplicate_vertex_metric_counts_clusters():
    def build(count):
        def make(bm):
            bmesh.ops.create_cube(bm, size=0.2)
            for _ in range(count):
                bm.verts.new((2, 0, 0))
        return make

    triples = fx.mesh_object("Triples", build(3))
    pairs = fx.mesh_object("Pairs", build(2))
    r = _qa().run(objects=["Triples"], uv=False, max_tris=1)
    assert r["objects"]["Triples"]["duplicate_verts"] == 2, r["objects"]["Triples"]
    r = _qa().run(objects=["Pairs"], uv=False, max_tris=1)
    assert r["objects"]["Pairs"]["duplicate_verts"] == 1, r["objects"]["Pairs"]
    assert triples and pairs


def test_mirrored_object_is_not_inside_out_and_empty_mesh_is_flagged():
    c = fx.cube("Mirror", location=(0, 0, 1))
    c.scale = (-1, 1, 1)
    r = _qa().run(objects=["Mirror"], uv=False)
    assert r["objects"]["Mirror"]["inside_out_islands"] == 0, r
    assert any("negative scale" in e for e in r["errors"]), r
    fx.mesh_object("Hollow", lambda bm: None)
    r = _qa().run(objects=["Hollow"], uv=False)
    assert r["errors"] == ["Hollow: mesh has no faces"], r


def test_qa_empty_mesh_with_arrays():
    fx.mesh_object("Hollow", lambda bm: None)
    r = _qa().run(objects=["Hollow"], uv=False)
    assert r["ok"] and r["errors"] == ["Hollow: mesh has no faces"], r
    # meshes that only own loose vertices have no triangles: empty arrays and an empty BVH
    fx.mesh_object("LoneA", lambda bm: bm.verts.new((0, 0, 0)))
    fx.mesh_object("LoneB", lambda bm: bm.verts.new((5, 0, 0)))
    r = _qa().run(objects=["LoneA", "LoneB"], uv=False)
    assert r["ok"] and not r["zfighting"] and r["floating"], r


def test_qa_classification_signature():
    box = fx.unwrap(fx.cube("SM_Box", location=(0, 0, 1)))
    box.data.materials.append(bpy.data.materials.new("M_Box"))
    fx.zfight_pair()
    for name, loc in (("ZF_A", (20, 0, 0)), ("ZF_B", (20.5, 0, 0)), ("ZF_Self", (25, 0, 0))):
        bpy.data.objects[name].location = loc
    body, floater = fx.detached_part()
    body.location, floater.location = (0, 20, 0), (3, 20, 3)
    fx.uv_sphere("Head", radius=1, location=(0, 0, 31))
    fx.uv_sphere("Eye", radius=0.2, location=(0, -0.6, 31.2))
    stack = fx.plane("Stack", location=(30, 0, 0))
    bpy.context.view_layer.update()
    bm = bmesh.new()
    bm.from_mesh(stack.data)
    bmesh.ops.subdivide_edges(bm, edges=bm.edges[:], cuts=7, use_grid_fill=True)
    bm.to_mesh(stack.data)
    bm.free()
    lay = stack.data.uv_layers.new(name="UVMap")
    for p in stack.data.polygons:
        for i, li in enumerate(p.loop_indices):
            lay.data[li].uv = ((0, 0), (1, 0), (1, 1), (0, 1))[i]
    names = ["SM_Box", "ZF_A", "ZF_B", "ZF_Self", "Body", "Floater", "Head", "Eye", "Stack"]
    r = _qa().run(objects=names)
    assert r["objects"]["SM_Box"]["tris"] == 12 and r["objects"]["SM_Box"]["islands"] == 1
    assert any("ZF_A<->ZF_B" in z["where"] for z in r["zfighting"]), r["zfighting"]
    assert {"Body", "Floater"} <= {f["object"] for f in r["floating"]}, r["floating"]
    assert "Eye" in {e["object"] for e in r["enclosed"]}, r["enclosed"]
    assert r["objects"]["Stack"]["uv_overlap_pct"] == 100.0
    assert r["objects"]["Stack"]["uv_coverage_pct"] == 100.0


def _reference_uv_pct(me, n=128):
    """Plain per-cell raster of the fan triangles; the same inclusive edge rule and 128 grid."""
    lay = me.uv_layers.active
    uv = [tuple(lay.data[i].uv) for i in range(len(me.loops))]
    owner = [[-1] * n for _ in range(n)]
    over = [[False] * n for _ in range(n)]
    for p in me.polygons:
        pts = [uv[i] for i in p.loop_indices]
        for xi in range(n):
            cx = (xi + .5) / n
            for yi in range(n):
                cy = (yi + .5) / n
                inside = False
                for i in range(1, len(pts) - 1):
                    t = (pts[0], pts[i], pts[i + 1])
                    d = [(t[(k + 1) % 3][0] - t[k][0]) * (cy - t[k][1])
                         - (t[(k + 1) % 3][1] - t[k][1]) * (cx - t[k][0]) for k in range(3)]
                    if ((d[0] >= 0 and d[1] >= 0 and d[2] >= 0)
                            or (d[0] <= 0 and d[1] <= 0 and d[2] <= 0)):
                        inside = True
                        break
                if not inside:
                    continue
                if owner[xi][yi] >= 0 and owner[xi][yi] != p.index:
                    over[xi][yi] = True
                else:
                    owner[xi][yi] = p.index
    used = sum(1 for row in owner for v in row if v >= 0)
    ov = sum(1 for row in over for v in row if v)
    return round(100 * ov / max(used, 1), 2), round(100 * used / n / n, 1)


def _uv_quads(name, tiles):
    def build(bm):
        for k in range(len(tiles)):
            bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=1.0,
                                  matrix=Matrix.Translation((2.5 * k, 0, 0)))
    ob = fx.mesh_object(name, build)
    lay = ob.data.uv_layers.new(name="UVMap")
    for p in ob.data.polygons:
        for i, li in enumerate(p.loop_indices):
            lay.data[li].uv = tiles[p.index][i]
    return ob


def test_uv_raster_counters_match_masks():
    import _bpyx as bx
    qa = _qa()
    full = ((0, 0), (1, 0), (1, 1), (0, 1))
    cases = {
        "Partial": (full, ((0, 0), (.5, 0), (.5, .5), (0, .5))),  # no early exit; 25% overlap
        "Stacked": (full, full),                                  # early exit after two faces; 100/100
    }
    for name, tiles in cases.items():
        ob = _uv_quads(name, tiles)
        me, lay = ob.data, ob.data.uv_layers.active
        raw = np.empty(len(me.loops) * 2, np.float64)
        lay.data.foreach_get("uv", raw)
        uv = raw.reshape(-1, 2)
        starts, totals = bx.uv_loop_ranges(me)
        area2 = bx.uv_area2(me, lay, uv)
        owner, over, assigned, overlap = qa._uv_raster(uv, starts, totals, area2, 10000)
        assert assigned == int((owner >= 0).sum()), name
        assert overlap == int(over.sum()), name
        assert round(100 * overlap / max(assigned, 1), 2) == (100.0 if name == "Stacked" else 25.0), name


def test_uv_stats_matches_reference():
    def build(bm):
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=1.0)   # full 0-1 tile
        bmesh.ops.create_grid(bm, x_segments=1, y_segments=1, size=0.5,
                              matrix=Matrix.Translation((3, 0, 0)))       # lower-left quarter
    ob = fx.mesh_object("TwoQuads", build)
    lay = ob.data.uv_layers.new(name="UVMap")
    tiles = (((0, 0), (1, 0), (1, 1), (0, 1)), ((0, 0), (.5, 0), (.5, .5), (0, .5)))
    for p in ob.data.polygons:
        for i, li in enumerate(p.loop_indices):
            lay.data[li].uv = tiles[p.index][i]
    m = _qa()._uv_stats(ob)
    overlap, coverage = _reference_uv_pct(ob.data)
    assert (m["uv_overlap_pct"], m["uv_coverage_pct"]) == (overlap, coverage) == (25.0, 100.0), m


def test_review_shots_material_mode_shows_image_textures():
    requires_gpu()
    ob = fx.unwrap(fx.cube("SM_Box", location=(0, 0, 0)))
    img = bpy.data.images.new("Green", 8, 8)
    img.generated_color = (0, 1, 0, 1)
    mat = bpy.data.materials.new("M_Tex")  # viewport color stays default grey: only the texture is green
    tex = mat.node_tree.nodes.new("ShaderNodeTexImage")
    tex.image = img
    bsdf = next(n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    mat.node_tree.links.new(tex.outputs["Color"], bsdf.inputs["Base Color"])
    ob.data.materials.append(mat)
    r = skill_module("blender-asset-qa", "review_shots").run(out=str(TMP / "qa_tex.png"), res=64, mode="material",
                                                             views=["three_quarter"])
    im = bpy.data.images.load(r["sheet"])
    px = np.array(im.pixels[:]).reshape(-1, 4)
    bpy.data.images.remove(im)
    green = int(((px[:, 1] > px[:, 0] + 0.2) & (px[:, 1] > px[:, 2] + 0.2)).sum())
    assert green > 300, f"texture colour not shown ({green} green pixels)"
