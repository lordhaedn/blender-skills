import argparse
import contextlib
import io
import json
import os

import bpy
from run_all import TMP, skill_module

REF = "blender-reference-fidelity"


@contextlib.contextmanager
def patched(obj, **attrs):
    old = {key: getattr(obj, key) for key in attrs}
    for key, value in attrs.items():
        setattr(obj, key, value)
    try:
        yield
    finally:
        for key, value in old.items():
            setattr(obj, key, value)


def _rc():
    return skill_module(REF, "_reference_common")


def _save_rgba_top(path, rgba):
    rc = _rc()
    return rc.save_rgba_top(str(path), rgba)


def _mask_png(path, shape, size=24):
    import numpy as np
    rgba = np.zeros((size, size, 4), dtype=np.float32)
    rgba[..., :3] = 1.0
    if shape == "square":
        a = max(1, size // 4)
        rgba[a : size - a, a : size - a, 3] = 1.0
        rgba[a : size - a, a : size - a, :3] = (1.0, 0.0, 0.0)
    elif shape == "cross":
        a = max(1, size // 4)
        rgba[a : size - a, size // 2 - 1 : size // 2 + 1, 3] = 1.0
        rgba[size // 2 - 1 : size // 2 + 1, a : size - a, 3] = 1.0
    else:
        raise ValueError(shape)
    _save_rgba_top(path, rgba)
    return path


def _probe_spec(reference, out_path, **extra):
    probe = skill_module(REF, "reference_probe")
    payload = {"reference": str(reference), "view": "front", "out": str(out_path)}
    payload.update(extra)
    result = probe.run(payload)
    assert result["ok"], result
    return result


def _red_reference(path, size=32):
    import numpy as np
    rgba = np.zeros((size, size, 4), dtype=np.float32)
    a = max(2, size // 4)
    b = size - a
    rgba[a:b, a:b, :3] = (1.0, 0.0, 0.0)
    rgba[a:b, a:b, 3] = 1.0
    _save_rgba_top(path, rgba)
    return path


def _create_cube(name, size, location):
    import bmesh
    mesh = bpy.data.meshes.new(name + "Mesh")
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=size)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _fake_render_writer(hook=None, bad_resolution=None, shaded_color=(1.0, 0.0, 0.0, 1.0)):
    import numpy as np
    rc = _rc()

    def render():
        scene = bpy.context.scene
        path = scene.render.filepath
        resolution = bad_resolution or scene.render.resolution_x
        if hook is not None:
            hook()
        rgba = np.ones((resolution, resolution, 4), dtype=np.float32)
        if scene.render.film_transparent:
            rgba[..., :3] = 1.0
            rgba[..., 3] = 0.0
            a = max(1, resolution // 6)
            rgba[a : resolution - a, a : resolution - a, :3] = 1.0
            rgba[a : resolution - a, a : resolution - a, 3] = 1.0
        elif "clay" in os.path.basename(path):
            rgba[..., :3] = (0.5, 0.5, 0.5)
        else:
            rgba[..., :3] = shaded_color[:3]
        rc.save_rgba_raw(path, rgba)
        return {"FINISHED"}

    return render


def test_compare_silhouette_normalizes_and_reports_profiles():
    reference, render = TMP / "ref_compare_a.png", TMP / "ref_compare_b.png"
    _mask_png(reference, "square")
    _mask_png(render, "square")
    compare = skill_module(REF, "compare_silhouette")
    same = compare.run({"reference": str(reference), "render": str(render), "size": 32})
    assert same["ok"] and same["iou"] == 1.0, same
    assert same["diff_path"] and os.path.isfile(same["diff_path"]), same
    assert same["aspect_delta"] == 0.0 and same["profile_max_error"] == 0.0, same
    assert len(same["reference_profile"]) == 32 and len(same["render_profile"]) == 32
    assert same["aspect_ratios"]["reference"] == same["render"]["stats"]["aspect"]
    _mask_png(render, "cross")
    different = compare.run({"reference": str(reference), "render": str(render),
                             "size": 32, "save_diff": False, "profile_samples": 16})
    assert different["ok"] and 0.2 < different["iou"] < 0.9, different
    assert different["diff_path"] is None
    assert len(different["reference_profile"]) == 16
    assert different["profile_max_error"] > 0.0, different


def test_payload_helpers_and_path_containment():
    rc = _rc()
    assert rc.payload_dict(None) == {}
    assert rc.payload_dict("") == {}
    assert rc.payload_dict('{"a": 1}') == {"a": 1}
    for bad in ("not-json", "[1, 2]"):
        try:
            rc.payload_dict(bad)
            raise AssertionError("expected failure for %r" % bad)
        except (TypeError, ValueError):
            pass
    assert rc.merge_payload({"a": 1}, a=2, b=None) == {"a": 2}
    assert rc.json_value(3) == 3 and rc.json_value('{"a": 1}') == {"a": 1}
    cases = {"../escape": "escape", "/tmp/escape": "tmp_escape", "a/b": "a_b", "": "output"}
    for value, expected in cases.items():
        assert rc.sanitize_filename_component(value) == expected, value
    root = str(TMP / "ref_safe")
    path = rc.safe_output_path(root, "front", "../escape", "shaded")
    assert os.path.dirname(path) == os.path.abspath(root)
    assert ".." not in os.path.basename(path) and "escape" in os.path.basename(path)
    assert rc.contained_path(root, "mask.png") == os.path.join(os.path.abspath(root), "mask.png")
    try:
        rc.contained_path(root, str(TMP / "outside_mask.png"))
        raise AssertionError("expected path escape rejection")
    except ValueError as exc:
        assert "outside" in str(exc)
    for bad in ("/x", "[1,2]", [0.2, 0.2, 0.1, 0.5], [0, 0, 1.2, 1]):
        try:
            rc.validate_normalized_box(bad)
            raise AssertionError("expected invalid box %r" % (bad,))
        except ValueError:
            pass


def test_malformed_payloads_and_invalid_numeric_inputs():
    for name in ("compare_silhouette", "reference_probe", "render_compare",
                 "sample_palette", "fidelity_gate"):
        module = skill_module(REF, name)
        for bad in ("not-json", "[1, 2]"):
            result = module.run(bad)
            assert isinstance(result, dict) and result.get("ok") is False, (name, bad, result)
    compare = skill_module(REF, "compare_silhouette")
    for payload, token in (
        ({"reference": "/x", "render": "/y", "size": 4}, "size"),
        ({"reference": "/x", "render": "/y", "erode": -1}, "erode"),
        ({"reference": "/x", "render": "/y", "bg_tolerance": 2.0}, "bg_tolerance"),
        ({"reference": "/x", "render": "/y", "profile_samples": 1}, "profile_samples"),
    ):
        result = compare.run(payload)
        assert result["ok"] is False and token in result["error"], (payload, result)
    probe = skill_module(REF, "reference_probe")
    ref = _mask_png(TMP / "ref_probe_bad.png", "square")
    for payload, token in (
        ({"reference": str(ref), "out": str(TMP / "p.json"), "size": 1}, "size"),
        ({"reference": str(ref), "out": str(TMP / "p.json"), "colors": 0}, "colors"),
        ({"reference": str(ref), "out": str(TMP / "p.json"), "bg_tolerance": 2}, "bg_tolerance"),
    ):
        result = probe.run(payload)
        assert result["ok"] is False and token in result["error"], (payload, result)
    render = skill_module(REF, "render_compare")
    _create_cube("InvalidCube", 1.0, (0, 0, 0.5))
    for payload, token in (
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "resolution": 0}, "resolution"),
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "samples": 0}, "samples"),
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "margin": 0}, "margin"),
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "passes": ["wire"]}, "pass"),
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "views": ["top"]}, "view"),
        ({"reference": str(ref), "objects": ["InvalidCube"], "output_dir": str(TMP / "bad_r"),
          "focus_box": {"min": [1, 0, 0], "max": [0, 1, 1]}}, "focus_box"),
    ):
        result = render.run(payload)
        assert result["ok"] is False and token in result["error"], (payload, result)
    palette = skill_module(REF, "sample_palette")
    result = palette.run({"image": str(ref), "regions": {"x": [0, 0, 1, 1]}, "colors": 0})
    assert result["ok"] is False and "colors" in result["error"]
    result = palette.run({"image": str(ref), "regions": {"x": [0.8, 0.8, 0.2, 0.2]}})
    assert result["ok"] is False and "x must satisfy" in result["error"]


def test_robust_border_fit_residuals_use_final_keep_set():
    rc = _rc()
    import numpy as np
    size = 80
    yy, xx = np.mgrid[0:size, 0:size]
    rgb = np.stack(
        [0.2 + 0.6 * xx / (size - 1), 0.3 + 0.4 * yy / (size - 1),
         0.5 + 0.2 * (xx + yy) / (size * 2)],
        axis=-1,
    ).astype(np.float32)
    border = np.zeros((size, size), dtype=bool)
    band = 6
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True
    rgb[:band, 10:20] = 0.95
    coef, residual, keep = rc._robust_border_fit(rgb, border)
    ys, xs = np.nonzero(border)
    samples = rgb[ys, xs]
    nx = (xs.astype(np.float32) / (size - 1)) * 2.0 - 1.0
    ny = (ys.astype(np.float32) / (size - 1)) * 2.0 - 1.0
    design = rc._design_matrix(nx, ny)
    assert keep.sum() >= design.shape[1] + 8
    refit, _, _, _ = np.linalg.lstsq(design[keep], samples[keep], rcond=None)
    assert np.allclose(coef, refit, atol=1e-4)
    expected = np.linalg.norm(samples - design @ coef, axis=1)
    assert np.allclose(residual, expected, atol=1e-4)


def test_background_segmentation_and_large_mask_return_source_size():
    rc = _rc()
    import numpy as np
    size = 200
    reference = np.ones((size, size, 4), dtype=np.float32)
    gradient = np.linspace(0.15, 0.85, size, dtype=np.float32)
    reference[:, :, 0] = gradient[None, :]
    reference[:, :, 1] = gradient[None, :]
    reference[:, :, 2] = gradient[None, :]
    reference[60:140, 70:130, :3] = (0.9, 0.1, 0.1)
    render = np.zeros((size, size, 4), dtype=np.float32)
    render[60:140, 70:130, :3] = 1.0
    render[60:140, 70:130, 3] = 1.0
    ref_path, render_path = TMP / "ref_grad_ref.png", TMP / "ref_grad_render.png"
    _save_rgba_top(ref_path, reference)
    _save_rgba_top(render_path, render)
    compare = skill_module(REF, "compare_silhouette")
    result = compare.run(
        {"reference": str(ref_path), "render": str(render_path), "size": 64, "save_diff": False}
    )
    assert result["ok"] and result["iou"] > 0.9, result
    extraction = result["reference"]["extraction"]
    assert extraction["source"] == "background", extraction
    assert 0.02 < extraction["coverage"] < 0.95, extraction
    assert not any("failed" in warning for warning in result["warnings"]), result["warnings"]
    height, width = 800, 1400
    pixels = np.zeros((height, width, 4), dtype=np.float32)
    pixels[..., 3] = 1.0
    gradient = np.linspace(0.1, 0.9, width, dtype=np.float32)
    pixels[..., 0] = gradient[None, :]
    pixels[..., 1] = gradient[None, :]
    pixels[..., 2] = gradient[None, :]
    pixels[200:600, 500:900, :3] = (0.9, 0.1, 0.1)
    mask, info = rc._segment_background(pixels)
    assert mask.shape == (height, width) and mask.any(), (mask.shape, info)


def test_reference_probe_extracts_deterministic_top_left_spec():
    import numpy as np
    image = TMP / "probe_top_left.png"
    rgba = np.zeros((60, 40, 4), dtype=np.float32)
    rgba[5:16, 8:21, :3] = (1.0, 0.0, 0.0)
    rgba[5:16, 8:21, 3] = 1.0
    _save_rgba_top(image, rgba)
    spec_path = TMP / "probe_spec" / "reference_spec.json"
    result = _probe_spec(
        image,
        spec_path,
        view="front",
        size=6,
        colors=2,
        parts={"top": [0.2, 0.05, 0.6, 0.3]},
        palette_regions={"body": [0.2, 0.08, 0.5, 0.25]},
    )
    assert result["spec_path"] == os.path.abspath(str(spec_path))
    assert os.path.isfile(result["mask_path"]), result
    root = os.path.dirname(os.path.abspath(str(spec_path)))
    assert os.path.commonpath([root, result["mask_path"]]) == root
    assert abs(result["aspect"] - 13.0 / 11.0) < 1e-4, result
    bbox = result["bbox"]
    assert abs(bbox[0] - 8 / 40) < 1e-4 and abs(bbox[1] - 5 / 60) < 1e-4, bbox
    assert abs(bbox[2] - 21 / 40) < 1e-4 and abs(bbox[3] - 16 / 60) < 1e-4, bbox
    assert len(result["width_profile"]) == 6
    assert abs(result["width_profile"][2]["width_fraction"] - 13.0 / 11.0) < 1e-4
    assert abs(result["parts"]["top"]["relative_width"] - (0.4 / (13 / 40))) < 1e-4
    palette = result["palette"]["body"]["dominant"]
    assert palette[0]["hex"] == "#FF0000" and palette[0]["share"] == 1.0, palette
    assert palette[0]["srgb"] == [1.0, 0.0, 0.0] and palette[0]["linear"] == [1.0, 0.0, 0.0]
    with open(spec_path, "r", encoding="utf-8") as stream:
        spec = json.load(stream)
    assert spec["version"] == 1 and "front" in spec["views"]
    assert spec["acceptance"] == {
        "min_iou": 0.85, "max_aspect_delta": 0.08, "max_profile_error": 0.06,
        "max_palette_delta": 0.12, "min_resolution": 1024,
    }
    assert not list(spec_path.parent.glob(".tmp_*.json"))
    mask_pixels, _ = _rc().load_rgba_top(result["mask_path"])
    assert mask_pixels.shape[:2] == (60, 40)
    assert mask_pixels[5, 8, 3] > 0.5 and mask_pixels[0, 0, 3] < 0.5

    spec["acceptance"]["min_iou"] = 0.9
    _rc().atomic_write_json(spec_path, spec)
    second = _probe_spec(image, spec_path, view="left", size=4)
    assert second["acceptance"]["min_iou"] == 0.9
    with open(spec_path, "r", encoding="utf-8") as stream:
        merged = json.load(stream)
    assert set(merged["views"]) == {"front", "left"}

    probe = skill_module(REF, "reference_probe")
    escape = probe.run({
        "reference": str(image), "out": str(spec_path),
        "mask_out": str(TMP / "escaped_mask.png"),
    })
    assert escape["ok"] is False and "outside" in escape["error"], escape
    invalid_box = probe.run({
        "reference": str(image), "out": str(spec_path),
        "parts": {"bad": [0.7, 0.2, 0.2, 0.5]},
    })
    assert invalid_box["ok"] is False and "parts.bad" in invalid_box["error"], invalid_box
    missing = probe.run({"reference": str(TMP / "does_not_exist.png"), "out": str(spec_path)})
    assert missing["ok"] is False and "not found" in missing["error"].lower(), missing
    relative = probe.run({"reference": "relative.png", "out": str(spec_path)})
    assert relative["ok"] is False and "absolute" in relative["error"], relative
    bad_crop = probe.run({
        "reference": str(image), "out": str(spec_path), "crop": [0.8, 0.1, 0.2, 0.5],
    })
    assert bad_crop["ok"] is False and "crop" in bad_crop["error"], bad_crop


def test_reference_probe_crop_measurements_use_cropped_frame():
    import numpy as np
    image = TMP / "probe_crop.png"
    rgba = np.zeros((60, 40, 4), dtype=np.float32)
    rgba[5:16, 8:21, :3] = (0.0, 1.0, 0.0)
    rgba[5:16, 8:21, 3] = 1.0
    _save_rgba_top(image, rgba)
    spec_path = TMP / "probe_crop_spec" / "reference_spec.json"
    result = _probe_spec(
        image,
        spec_path,
        view="front",
        crop=[0.0, 0.0, 0.5, 1.0],
        size=4,
        colors=1,
        parts={"piece": [0.4, 0.05, 0.9, 0.3]},
        palette_regions={"piece": [0.45, 0.1, 0.8, 0.25]},
    )
    assert result["frame_size"] == [20, 60], result
    assert result["source_size"] == [40, 60], result
    bbox = result["bbox"]
    assert abs(bbox[0] - 8 / 20) < 1e-4 and abs(bbox[1] - 5 / 60) < 1e-4, bbox
    assert abs(bbox[2] - 20 / 20) < 1e-4 and abs(bbox[3] - 16 / 60) < 1e-4, bbox
    assert abs(result["aspect"] - 12 / 11) < 1e-4, result
    assert abs(result["parts"]["piece"]["relative_width"] - (0.5 / (12 / 20))) < 1e-4
    mask_pixels, _ = _rc().load_rgba_top(result["mask_path"])
    assert mask_pixels.shape[:2] == (60, 20)
    palette = result["palette"]["piece"]["dominant"]
    assert palette and palette[0]["hex"] == "#00FF00", palette


def test_reference_probe_segments_opaque_background():
    import numpy as np
    size = 120
    rgba = np.ones((size, size, 4), dtype=np.float32)
    gradient = np.linspace(0.15, 0.85, size, dtype=np.float32)
    rgba[:, :, 0] = gradient[None, :]
    rgba[:, :, 1] = gradient[None, :]
    rgba[:, :, 2] = gradient[None, :]
    rgba[30:90, 40:80, :3] = (0.9, 0.1, 0.1)
    image = TMP / "probe_opaque.png"
    _save_rgba_top(image, rgba)
    spec_path = TMP / "probe_opaque" / "reference_spec.json"
    result = _probe_spec(image, spec_path, view="front", size=8)
    assert result["extraction"]["source"] == "background", result
    assert 0.02 < result["coverage"] < 0.95, result
    assert result["aspect"] is not None and result["bbox"] is not None
    assert any("background color" in warning for warning in result["warnings"]), result["warnings"]


def test_render_compare_renders_parts_compares_and_restores_state():
    scene = bpy.context.scene
    body = _create_cube("HeroBody", 2.0, (0.0, 0.0, 1.0))
    hat = _create_cube("HeroHat", 0.8, (0.0, 0.0, 2.4))
    other = _create_cube("OtherProp", 1.0, (8.0, 0.0, 0.5))
    reference = _red_reference(TMP / "render_compare_ref.png", size=32)
    spec_path = TMP / "render_compare_spec" / "reference_spec.json"
    _probe_spec(
        reference, spec_path, view="front", size=8,
        palette_regions={"main": [0.3, 0.3, 0.7, 0.7]},
    )
    user_world = bpy.data.worlds.new("REF_USER_WORLD")
    scene.world = user_world
    user_camera = bpy.data.objects.new("REF_USER_CAM", bpy.data.cameras.new("REF_USER_CAM"))
    scene.collection.objects.link(user_camera)
    scene.camera = user_camera
    existing_light = bpy.data.objects.new("REF_USER_LIGHT", bpy.data.lights.new("REF_USER_LIGHT", "SUN"))
    scene.collection.objects.link(existing_light)
    user_override = bpy.data.materials.new("REF_USER_OVERRIDE")
    view_layer = bpy.context.view_layer
    view_layer.material_override = user_override
    scene.render.resolution_x, scene.render.resolution_y = 321, 123
    scene.render.resolution_percentage = 50
    scene.render.film_transparent = True
    scene.render.filepath = "ORIGINAL_PATH"
    scene.render.use_compositing = True
    scene.render.use_sequencer = True
    scene.render.use_border = True
    scene.view_settings.exposure = 1.25
    user_hide = existing_light.hide_render
    objects_before = sorted(obj.name for obj in bpy.data.objects)

    render = skill_module(REF, "render_compare")
    output_dir = TMP / "render_compare_out"
    seen = {}

    def hook():
        seen["other_hidden"] = other.hide_render
        seen["body_hidden"] = body.hide_render
        seen["hat_hidden"] = hat.hide_render
        seen["light_hidden"] = existing_light.hide_render
        seen["camera"] = scene.camera.name if scene.camera else None
        seen["world"] = scene.world.name if scene.world else None
        seen["resolution"] = scene.render.resolution_x
        seen["filepath"] = scene.render.filepath
        seen["compositing"] = scene.render.use_compositing
        seen["sequencer"] = scene.render.use_sequencer
        seen["border"] = scene.render.use_border

    payload = {
        "spec": str(spec_path),
        "objects": ["HeroBody", "HeroHat"],
        "views": ["front"],
        "output_dir": str(output_dir),
        "resolution": 16,
        "samples": 1,
        "tag": "v1",
    }
    with patched(render, _render_still=_fake_render_writer(hook=hook)):
        result = render.run(payload)
    assert result["ok"], result
    assert result["objects"] == ["HeroBody", "HeroHat"]
    view = result["views"]["front"]
    for key in ("shaded", "clay", "silhouette", "reference_crop", "diff", "compare_json"):
        assert view["paths"].get(key) and os.path.isfile(view["paths"][key]), (key, view)
    for key in ("shaded", "clay", "silhouette", "reference_crop"):
        assert _rc().image_size(view["paths"][key]) == [16, 16], key
    assert os.path.isfile(result["contact_sheet"])
    assert _rc().image_size(result["contact_sheet"])[0] > 0
    metrics = view["metrics"]
    assert abs(metrics["iou"] - 1.0) < 0.05, metrics
    assert abs(metrics["aspect_delta"] - 0.0) < 0.05, metrics
    assert metrics["profile_max_error"] < 0.1, metrics
    assert "palette_delta" in metrics, metrics
    assert metrics["render_resolution"] == [16, 16]
    assert "front" in result["compare_results"]
    with open(view["paths"]["compare_json"], "r", encoding="utf-8") as stream:
        comparison = json.load(stream)
    assert comparison["view"] == "front" and comparison["metrics"]["iou"] == metrics["iou"]
    bbox = view["render_bbox"]
    assert bbox["min"][2] < 0.01 and bbox["max"][2] > 2.7, bbox
    assert bbox["max"][0] < 2.0 and bbox["min"][0] > -2.0, bbox
    assert abs(bbox["max"][0] - 1.0) < 1e-3 and abs(bbox["min"][0] + 1.0) < 1e-3, bbox
    assert any("full-resolution" in warning for warning in view["warnings"]), view["warnings"]
    assert seen["other_hidden"] is True and seen["body_hidden"] is False and seen["hat_hidden"] is False, seen
    assert seen["light_hidden"] is True, seen
    assert seen["camera"] != "REF_USER_CAM" and seen["camera"].startswith("_RF_"), seen
    assert seen["world"] != "REF_USER_WORLD" and seen["world"].startswith("_RF_"), seen
    assert seen["resolution"] == 16 and "front_v1" in seen["filepath"], seen
    assert seen["compositing"] is False and seen["sequencer"] is False and seen["border"] is False, seen
    assert scene.camera is user_camera and scene.world is user_world
    assert scene.render.resolution_x == 321 and scene.render.resolution_y == 123
    assert scene.render.resolution_percentage == 50 and scene.render.film_transparent is True
    assert scene.render.filepath == "ORIGINAL_PATH"
    assert scene.render.use_compositing is True and scene.render.use_sequencer is True
    assert scene.render.use_border is True
    assert abs(scene.view_settings.exposure - 1.25) < 1e-6
    assert view_layer.material_override is user_override
    assert other.hide_render is False and existing_light.hide_render is user_hide
    assert sorted(obj.name for obj in bpy.data.objects) == objects_before
    assert not [obj for obj in bpy.data.objects if obj.name.startswith("_RF_")]
    assert not [mat for mat in bpy.data.materials if mat.name.startswith("_RF_")]
    assert not [world for world in bpy.data.worlds if world.name.startswith("_RF_")]
    assert bpy.data.collections.get("REF_CAMERAS") is None

    with patched(render, _render_still=_fake_render_writer()):
        second = render.run(dict(payload, tag="v2"))
    assert second["ok"], second
    assert sorted(obj.name for obj in bpy.data.objects) == objects_before
    assert second["views"]["front"]["paths"]["shaded"] != view["paths"]["shaded"]
    assert scene.camera is user_camera and scene.world is user_world

    with patched(render, _render_still=_fake_render_writer(hook=lambda: (_ for _ in ()).throw(
            RuntimeError("render exploded")))):
        failed = render.run(dict(payload, tag="v3"))
    assert failed["ok"] is False and "render exploded" in failed["error"], failed
    assert scene.camera is user_camera and scene.world is user_world
    assert not [obj for obj in bpy.data.objects if obj.name.startswith("_RF_")]

    with patched(render, _render_still=lambda: {"CANCELLED"}):
        cancelled = render.run(dict(payload, tag="v4"))
    assert cancelled["ok"] is False and "front" in cancelled["error"] and "CANCELLED" in cancelled["error"]
    assert "shaded" in cancelled["error"] and "front_v4_shaded.png" in cancelled["error"], cancelled
    assert scene.camera is user_camera and scene.world is user_world

    with patched(render, _render_still=_fake_render_writer(bad_resolution=4)):
        wrong_size = render.run(dict(payload, tag="v5"))
    assert wrong_size["ok"] is False and "expected 16x16" in wrong_size["error"], wrong_size
    assert scene.camera is user_camera and scene.world is user_world
    assert not [obj for obj in bpy.data.objects if obj.name.startswith("_RF_")]


def test_render_compare_simple_reference_focus_box_and_containment():
    scene = bpy.context.scene
    _create_cube("SoloBody", 2.0, (0.0, 0.0, 1.0))
    reference = _red_reference(TMP / "simple_ref.png", size=24)
    render = skill_module(REF, "render_compare")
    output_dir = TMP / "render_simple"
    focused = {"min": [-0.5, -0.5, 0.5], "max": [0.5, 0.5, 1.5]}
    with patched(render, _render_still=_fake_render_writer()):
        result = render.run({
            "reference": str(reference),
            "objects": ["SoloBody"],
            "output_dir": str(output_dir),
            "resolution": 16,
            "samples": 1,
            "focus_box": focused,
            "tag": "../escape",
        })
    assert result["ok"], result
    path = result["views"]["front"]["paths"]["shaded"]
    root = os.path.abspath(str(output_dir))
    assert os.path.dirname(path) == root and ".." not in os.path.basename(path), path
    assert "escape" in os.path.basename(path)
    assert result["views"]["front"]["render_bbox"]["min"] == [-0.5, -0.5, 0.5]
    assert result["views"]["front"]["render_bbox"]["max"] == [0.5, 0.5, 1.5]
    assert abs(result["views"]["front"]["camera"]["ortho_scale"] - 1.1) < 1e-3
    assert "palette_delta" not in result["views"]["front"]["metrics"]
    missing = render.run({"reference": str(reference), "objects": ["NoSuchObject"],
                          "output_dir": str(output_dir)})
    assert missing["ok"] is False and "NoSuchObject" in missing["error"], missing
    multi = render.run({"reference": str(reference), "views": ["front", "left"],
                        "output_dir": str(output_dir)})
    assert multi["ok"] is False and "exactly one view" in multi["error"], multi
    scene.render.use_compositing = True
    scene.render.use_sequencer = True
    with patched(render, _render_still=_fake_render_writer()):
        duplicate = render.run({
            "reference": str(reference),
            "objects": ["SoloBody", "SoloBody"],
            "output_dir": str(output_dir),
            "resolution": 16,
            "samples": 1,
            "tag": "dup",
        })
    assert duplicate["ok"], duplicate
    assert duplicate["objects"] == ["SoloBody"], duplicate
    assert scene.render.use_compositing is True and scene.render.use_sequencer is True
    assert scene.camera is None


def test_render_compare_warns_when_spec_mask_missing():
    _create_cube("MasklessBody", 2.0, (0.0, 0.0, 1.0))
    reference = _red_reference(TMP / "maskless_ref.png", size=24)
    spec_path = TMP / "maskless_spec" / "reference_spec.json"
    probed = _probe_spec(reference, spec_path, view="front", size=4)
    os.remove(probed["mask_path"])
    render = skill_module(REF, "render_compare")
    with patched(render, _render_still=_fake_render_writer()):
        result = render.run({
            "spec": str(spec_path),
            "objects": ["MasklessBody"],
            "output_dir": str(TMP / "maskless_out"),
            "resolution": 16,
            "samples": 1,
            "views": ["front"],
        })
    assert result["ok"], result
    warnings = result["views"]["front"]["warnings"]
    assert any("Spec mask not found" in warning for warning in warnings), warnings
    assert result["views"]["front"]["metrics"]["iou"] > 0.9


def test_render_compare_restore_continues_after_failed_property():
    render = skill_module(REF, "render_compare")
    scene = bpy.context.scene
    original_world = scene.world
    original_resolution = scene.render.resolution_x
    replacement_world = bpy.data.worlds.new("RESTORE_GUARD_WORLD")
    try:
        render._restore(scene, bpy.context.view_layer, {
            "camera": "not-a-camera-object",
            "world": replacement_world,
            "resolution_x": 123,
        })
        assert scene.world is replacement_world
        assert scene.render.resolution_x == 123
    finally:
        scene.world = original_world
        scene.render.resolution_x = original_resolution
        bpy.data.worlds.remove(replacement_world)


def test_sample_palette_dominant_colors_transparency_and_render_delta():
    import numpy as np
    palette = skill_module(REF, "sample_palette")
    image = TMP / "palette_ref.png"
    rgba = np.zeros((40, 40, 4), dtype=np.float32)
    rgba[:, 8:20, :3] = (1.0, 0.0, 0.0)
    rgba[:, 8:20, 3] = 1.0
    rgba[:, 20:32, :3] = (0.0, 0.0, 1.0)
    rgba[:, 20:32, 3] = 1.0
    rgba[:, 0:8, :3] = (0.0, 1.0, 0.0)
    rgba[:, 0:8, 3] = 0.0
    _save_rgba_top(image, rgba)
    render_image = TMP / "palette_render.png"
    rgba2 = np.zeros((40, 40, 4), dtype=np.float32)
    rgba2[:, 8:20, :3] = (0.0, 0.0, 1.0)
    rgba2[:, 8:20, 3] = 1.0
    rgba2[:, 20:32, :3] = (0.0, 0.0, 1.0)
    rgba2[:, 20:32, 3] = 1.0
    _save_rgba_top(render_image, rgba2)
    swatch = TMP / "palette_swatches.png"
    result = palette.run({
        "image": str(image),
        "regions": {"left": [0.05, 0.1, 0.45, 0.9], "right": [0.55, 0.1, 0.95, 0.9]},
        "render": str(render_image),
        "colors": 2,
        "out": str(swatch),
    })
    assert result["ok"], result
    assert result["region_order"] == ["left", "right"]
    left = result["regions"]["left"]["dominant"]
    right = result["regions"]["right"]["dominant"]
    assert left[0]["hex"] == "#FF0000" and left[0]["srgb"] == [1.0, 0.0, 0.0], left
    assert right[0]["hex"] == "#0000FF", right
    assert left[0]["share"] == 1.0 and "linear" in left[0] and "srgb" in left[0]
    assert result["regions"]["left"]["pixels"] > 0
    assert result["regions"]["left"]["delta"] > 0.5, result["regions"]["left"]
    assert result["regions"]["right"]["delta"] == 0.0, result["regions"]["right"]
    assert result["palette_delta_max"] >= 0.5
    assert os.path.isfile(str(swatch)) and os.path.getsize(str(swatch)) > 0
    assert _rc().image_size(str(swatch))[0] > 0
    repeat = palette.run({
        "image": str(image),
        "regions": {"left": [0.05, 0.1, 0.45, 0.9]},
        "colors": 2,
    })
    assert repeat["regions"]["left"]["dominant"] == left
    assert repeat["swatch_path"] is None

    reference = _red_reference(TMP / "palette_spec_ref.png", size=32)
    spec_path = TMP / "palette_spec" / "reference_spec.json"
    _probe_spec(reference, spec_path, view="front", palette_regions={"main": [0.3, 0.3, 0.7, 0.7]})
    from_spec = palette.run({"spec": str(spec_path), "view": "front", "region_names": ["main"]})
    assert from_spec["ok"] and "main" in from_spec["regions"], from_spec
    assert from_spec["regions"]["main"]["dominant"][0]["hex"] == "#FF0000"
    assert from_spec["spec"] == os.path.abspath(str(spec_path)) and from_spec["view"] == "front"
    unknown = palette.run({"spec": str(spec_path), "view": "front", "region_names": ["nope"]})
    assert unknown["ok"] is False and "unknown palette" in unknown["error"], unknown
    missing_view = palette.run({"spec": str(spec_path), "view": "left"})
    assert missing_view["ok"] is False and "not found in spec" in missing_view["error"], missing_view


def test_palette_spec_relative_path_and_crop_without_mask():
    import numpy as np
    image = TMP / "palette_crop_ref.png"
    rgba = np.zeros((60, 40, 4), dtype=np.float32)
    rgba[10:50, 10:20, :3] = (1.0, 0.0, 0.0)
    rgba[10:50, 10:20, 3] = 1.0
    _save_rgba_top(image, rgba)
    spec_path = TMP / "palette_crop_spec" / "reference_spec.json"
    probed = _probe_spec(
        image, spec_path, view="front", crop=[0.0, 0.0, 0.5, 1.0],
        palette_regions={"main": [0.5, 0.2, 1.0, 0.8]},
    )
    os.remove(probed["mask_path"])
    relative_spec = os.path.relpath(str(spec_path), os.getcwd())
    palette = skill_module(REF, "sample_palette")
    result = palette.run({"spec": relative_spec, "view": "front"})
    assert result["ok"], result
    assert result["spec"] == os.path.abspath(str(spec_path)), result
    dominant = result["regions"]["main"]["dominant"]
    assert dominant and dominant[0]["hex"] == "#FF0000", dominant
    assert any("mask" in warning for warning in result["warnings"]), result["warnings"]


def _gate_fixture(root, **overrides):
    root = root
    root.mkdir(parents=True, exist_ok=True)
    spec = overrides.pop("spec", {
        "version": 1,
        "coordinate_system": {"origin": "top-left"},
        "views": {"front": {"parts": {"hat_brim": {}, "coat": {}}}},
        "acceptance": {
            "min_iou": 0.85, "max_aspect_delta": 0.08, "max_profile_error": 0.06,
            "max_palette_delta": 0.12, "min_resolution": 16,
        },
    })
    spec_path = root / "reference_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    blend = root / "pre_final.blend"
    blend.write_bytes(b"blend checkpoint")
    base_time = 1_700_000_000.0
    os.utime(str(blend), (base_time, base_time))
    fresh = base_time + 10.0
    evidence = []
    for name in ("front_v1_shaded.png", "front_v1_diff.png"):
        path = root / name
        rc = _rc()
        import numpy as np
        arr = np.ones((8, 8, 4), dtype=np.float32) * 0.5
        rc.save_rgba_top(str(path), arr)
        os.utime(str(path), (fresh, fresh))
        evidence.append(str(path))
    comparison = overrides.pop("comparison", {
        "ok": True,
        "view": "front",
        "iou": 0.95,
        "aspect_delta": 0.01,
        "profile_max_error": 0.02,
        "palette_delta": 0.05,
        "reference_resolution": [16, 16],
        "render_resolution": [16, 16],
        "metrics": {
            "iou": 0.95, "aspect_delta": 0.01, "profile_max_error": 0.02,
            "palette_delta": 0.05, "reference_resolution": [16, 16],
            "render_resolution": [16, 16],
        },
        "warnings": ["comparison warning"],
    })
    comparison_path = root / "front_v1_compare.json"
    if comparison is not None:
        comparison_path.write_text(json.dumps(comparison), encoding="utf-8")
        os.utime(str(comparison_path), (fresh, fresh))
    manifest = overrides.pop("manifest", {
        "export_names": ["Body", "Hat"],
        "parts": {
            "hat_brim": {
                "view": "front", "reference_box": [0.2, 0.05, 0.8, 0.25],
                "evidence": evidence, "reviewed": True,
                "note": "Brim spans 0.9 of shoulder width; reviewed front and left crops.",
            },
            "coat": {
                "view": "front", "reference_box": [0.2, 0.3, 0.8, 0.9],
                "evidence": [evidence[0]], "reviewed": True,
                "note": "Coat taper checked against assembled silhouette.",
            },
        },
    })
    manifest_path = root / "evidence_manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    os.utime(str(manifest_path), (fresh, fresh))
    qa_path = overrides.pop("qa_path", root / "qa.json")
    qa = overrides.pop("qa", {"ok": True, "pass": True})
    qa_path.write_text(json.dumps(qa), encoding="utf-8")
    os.utime(str(qa_path), (fresh, fresh))
    export_path = root / "export.json"
    export = overrides.pop("export", {"ok": True, "pass": True, "names": ["Body", "Hat"]})
    export_path.write_text(json.dumps(export), encoding="utf-8")
    os.utime(str(export_path), (fresh, fresh))
    payload = {
        "spec": str(spec_path),
        "manifest": str(manifest_path),
        "blend": str(blend),
        "comparisons": [str(comparison_path)],
        "qa": str(qa_path),
        "export": str(export_path),
    }
    payload.update(overrides)
    return payload, {
        "root": root, "spec": spec_path, "blend": blend, "evidence": evidence,
        "comparison": comparison_path, "manifest": manifest_path, "qa": qa_path,
        "export": export_path, "fresh": fresh, "base_time": base_time,
    }


def test_fidelity_gate_passes_with_fresh_complete_evidence_and_checks():
    gate = skill_module(REF, "fidelity_gate")
    payload, paths = _gate_fixture(TMP / "gate_pass")
    result = gate.run(payload)
    assert result["ok"] and result["pass"], result
    assert result["errors"] == [], result["errors"]
    assert result["checks"]["parts"]["ok"] and result["checks"]["views"]["ok"]
    assert result["checks"]["qa"]["ok"] and result["checks"]["export"]["required"] is False
    assert result["metrics"]["front"]["iou"] == 0.95
    assert any("not aesthetics" in warning for warning in result["warnings"])
    assert "Gate passed" in result["next"]


def test_fidelity_gate_fails_missing_parts_manifest_and_stale_evidence():
    gate = skill_module(REF, "fidelity_gate")
    payload, paths = _gate_fixture(TMP / "gate_fail_parts")
    manifest = json.loads(paths["manifest"].read_text("utf-8"))
    del manifest["parts"]["coat"]
    manifest["parts"]["hat_brim"]["reviewed"] = False
    manifest["parts"]["hat_brim"]["note"] = "   "
    manifest["parts"]["hat_brim"]["reference_box"] = [0.5, 0.2, 0.2, 0.4]
    manifest["parts"]["hat_brim"]["view"] = "side"
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    os.utime(str(paths["manifest"]), (paths["fresh"], paths["fresh"]))
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False, result
    text = "\n".join(result["errors"])
    assert "coat" in text and "reviewed" in text and "note" in text and "reference_box" in text
    assert "not in the spec" in text, text

    payload, paths = _gate_fixture(TMP / "gate_fail_missing_part")
    payload["required_parts"] = ["hat_brim", "missing_part"]
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    assert any("missing_part" in error and "manifest" in error for error in result["errors"])

    payload, paths = _gate_fixture(TMP / "gate_fail_stale")
    old = paths["base_time"] - 5.0
    for path in paths["evidence"]:
        os.utime(path, (old, old))
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    assert any("older than the saved blend" in error for error in result["errors"]), result["errors"]
    os.utime(paths["comparison"], (old, old))
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    assert any("comparison result for view 'front' is older" in error for error in result["errors"])
    missing_evidence = paths["root"] / "gone.png"
    payload, paths = _gate_fixture(TMP / "gate_fail_missing_evidence")
    manifest = json.loads(paths["manifest"].read_text("utf-8"))
    manifest["parts"]["coat"]["evidence"] = [str(missing_evidence)]
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    assert any("does not exist" in error for error in result["errors"])


def test_fidelity_gate_fails_failed_metrics_resolution_qa_and_export_names():
    gate = skill_module(REF, "fidelity_gate")
    payload, paths = _gate_fixture(TMP / "gate_fail_metrics")
    bad = {
        "ok": True, "view": "front", "iou": 0.4, "aspect_delta": 0.5,
        "profile_max_error": 0.4, "palette_delta": 0.8,
        "metrics": {
            "iou": 0.4, "aspect_delta": 0.5, "profile_max_error": 0.4,
            "palette_delta": 0.8, "reference_resolution": [8, 8], "render_resolution": [16, 16],
        },
    }
    paths["comparison"].write_text(json.dumps(bad), encoding="utf-8")
    os.utime(str(paths["comparison"]), (paths["fresh"], paths["fresh"]))
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    text = "\n".join(result["errors"])
    assert "min_iou" in text and "max_aspect_delta" in text and "max_profile_error" in text
    assert "max_palette_delta" in text and "min_resolution" in text, text

    payload, paths = _gate_fixture(TMP / "gate_fail_missing_palette")
    no_palette = {
        "ok": True, "view": "front", "iou": 0.95, "aspect_delta": 0.01,
        "profile_max_error": 0.02,
        "metrics": {
            "iou": 0.95, "aspect_delta": 0.01, "profile_max_error": 0.02,
            "reference_resolution": [16, 16], "render_resolution": [16, 16],
        },
    }
    paths["comparison"].write_text(json.dumps(no_palette), encoding="utf-8")
    os.utime(str(paths["comparison"]), (paths["fresh"], paths["fresh"]))
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is False
    assert any("missing palette_delta" in error for error in result["errors"]), result["errors"]
    loose_spec = json.loads(paths["spec"].read_text("utf-8"))
    loose_spec["acceptance"]["max_palette_delta"] = None
    paths["spec"].write_text(json.dumps(loose_spec), encoding="utf-8")
    result = gate.run(payload)
    assert result["ok"] and result["pass"] is True, result

    payload, paths = _gate_fixture(TMP / "gate_fail_qa_export")
    result = gate.run(dict(payload, qa={"ok": True, "pass": False}, require_export=True))
    assert result["ok"] and result["pass"] is False
    text = "\n".join(result["errors"])
    assert "qa_check did not pass" in text
    result = gate.run(dict(payload, require_export=True, export={"ok": True, "pass": True}))
    assert result["ok"] and result["pass"] is False
    assert any("--names" in error for error in result["errors"]), result["errors"]
    result = gate.run(dict(payload, require_export=True, export={"pass": False, "names": ["Body"]}))
    assert result["ok"] and result["pass"] is False
    assert any("export check did not pass" in error for error in result["errors"])
    result = gate.run(dict(payload, require_export=True))
    assert result["ok"] and result["pass"] is True, result
    manifest = json.loads(paths["manifest"].read_text("utf-8"))
    manifest["export_names"] = ["Body", "Hat", "Cloak"]
    paths["manifest"].write_text(json.dumps(manifest), encoding="utf-8")
    result = gate.run(dict(payload, require_export=True))
    assert result["ok"] and result["pass"] is False
    assert any("Cloak" in error for error in result["errors"]), result["errors"]

    payload, paths = _gate_fixture(TMP / "gate_missing_qa")
    result = gate.run({"spec": payload["spec"], "manifest": payload["manifest"],
                       "blend": payload["blend"], "comparisons": payload["comparisons"],
                       "qa": None})
    assert result["ok"] and result["pass"] is False
    assert any("QA result is required" in error for error in result["errors"])


def test_fidelity_gate_requires_saved_blend_and_inline_freshness():
    gate = skill_module(REF, "fidelity_gate")
    payload, paths = _gate_fixture(TMP / "gate_blend")
    no_blend = dict(payload, blend=None)
    result = gate.run(no_blend)
    assert result["ok"] and result["pass"] is False
    assert any("pre_final.blend" in error for error in result["errors"]), result["errors"]
    result = gate.run(dict(no_blend, require_saved_blend=False))
    assert result["ok"] and result["pass"] is True, result
    missing_blend = dict(payload, blend=str(paths["root"] / "missing.blend"))
    result = gate.run(missing_blend)
    assert result["ok"] and result["pass"] is False
    assert any("not found" in error for error in result["errors"])
    comparison = json.loads(paths["comparison"].read_text("utf-8"))
    comparison.pop("generated_at", None)
    result = gate.run(dict(payload, comparisons=[comparison]))
    assert result["ok"] and result["pass"] is False
    assert any("no timestamp" in error for error in result["errors"]), result["errors"]
    comparison["generated_at"] = paths["fresh"]
    result = gate.run(dict(payload, comparisons=[comparison]))
    assert result["ok"] and result["pass"] is True, result
    render_result = {
        "ok": True,
        "views": {"front": {"metrics": {
            "iou": 0.95, "aspect_delta": 0.01, "profile_max_error": 0.02,
            "palette_delta": 0.05, "reference_resolution": [16, 16],
            "render_resolution": [16, 16],
        }}},
        "compare_results": {"front": comparison},
        "output_dir": str(paths["root"]),
    }
    result = gate.run(dict(payload, comparisons=[render_result]))
    assert result["ok"] and result["pass"] is True, result


def test_fidelity_gate_runner_require_pass_exit_code():
    gate = skill_module(REF, "fidelity_gate")
    payload, _ = _gate_fixture(TMP / "gate_runner")
    passed = gate.run(payload)
    failed = gate.run(dict(payload, qa={"pass": False}))
    runner = skill_module("blender-core", "run_in_blender")
    with contextlib.redirect_stdout(io.StringIO()):
        code_pass = runner._emit_live_result(dict(passed), argparse.Namespace(require_pass=True), "")
        code_fail = runner._emit_live_result(dict(failed), argparse.Namespace(require_pass=True), "")
        code_no_gate = runner._emit_live_result(dict(failed), argparse.Namespace(require_pass=False), "")
    assert passed["ok"] is True and passed["pass"] is True
    assert failed["ok"] is True and failed["pass"] is False
    assert code_pass == 0 and code_fail == 3 and code_no_gate == 0, (code_pass, code_fail, code_no_gate)
