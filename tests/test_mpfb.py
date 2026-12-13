import contextlib
import os
import sys
import types

import bpy
import numpy as np
from mathutils import Vector
from run_all import TMP, Skip, skill_module


def _skip_without_mpfb():
    try:
        mpfb = __import__("bl_ext.blender_org.mpfb", fromlist=["VERSION"])
        __import__(mpfb.__name__ + ".services", fromlist=["HumanService"])
    except Exception as exc:
        raise Skip("MPFB add-on not enabled: %s" % exc) from exc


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


def _create_mesh(name):
    mesh = bpy.data.meshes.new(name + "Mesh")
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _bbox():
    return {
        "min": Vector((-0.5, -0.5, 0.0)),
        "max": Vector((0.5, 0.5, 2.0)),
        "center": Vector((0.0, 0.0, 1.0)),
        "dimensions": Vector((1.0, 1.0, 2.0)),
    }


def _save_rgba_png(path, rgba):
    height, width = rgba.shape[:2]
    image = bpy.data.images.new("MPFB_RGBA", width=width, height=height, alpha=True)
    try:
        image.pixels.foreach_set(np.ascontiguousarray(rgba, dtype=np.float32).ravel())
        image.filepath_raw = str(path)
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)


def _mask_png(path, shape):
    size = 24
    rgba = np.zeros((size, size, 4), dtype=np.float32)
    rgba[..., :3] = 1.0
    if shape == "square":
        rgba[4:20, 4:20, 3] = 1.0
    elif shape == "cross":
        rgba[4:20, 10:14, 3] = 1.0
        rgba[10:14, 4:20, 3] = 1.0
    else:
        raise ValueError(shape)
    _save_rgba_png(path, rgba)


def _fake_render_writer():
    def render():
        scene = bpy.context.scene
        path = scene.render.filepath
        resolution = scene.render.resolution_x
        pixels = np.ones(resolution * resolution * 4, dtype=np.float32)
        image = bpy.data.images.new("FAKE_RENDER", width=resolution, height=resolution, alpha=True)
        try:
            image.pixels.foreach_set(pixels)
            image.filepath_raw = path
            image.file_format = "PNG"
            image.save()
        finally:
            bpy.data.images.remove(image)
        return {"FINISHED"}

    return render


def test_compare_silhouette_normalizes_and_writes_diff():
    reference, render = TMP / "mpfb_ref.png", TMP / "mpfb_render.png"
    _mask_png(reference, "square")
    _mask_png(render, "square")
    compare = skill_module("blender-mpfb-character", "compare_silhouette")
    same = compare.run({"reference": str(reference), "render": str(render), "size": 32})
    assert same["ok"] and same["iou"] == 1.0, same
    assert same["diff_path"] and os.path.isfile(same["diff_path"]), same
    _mask_png(render, "cross")
    different = compare.run({"reference": str(reference), "render": str(render),
                             "size": 32, "save_diff": False})
    assert different["ok"] and 0.2 < different["iou"] < 0.9, different
    assert different["diff_path"] is None


def test_payload_helpers():
    mc = skill_module("blender-mpfb-character", "_mpfb_common")
    assert mc.payload_dict(None) == {}
    assert mc.payload_dict("") == {}
    assert mc.payload_dict("   ") == {}
    source = {"a": 1}
    copied = mc.payload_dict(source)
    assert copied == source and copied is not source
    assert mc.payload_dict('{"a": 1}') == {"a": 1}
    for bad in ("not-json", "[1, 2]"):
        try:
            mc.payload_dict(bad)
            raise AssertionError("expected failure for %r" % bad)
        except (TypeError, ValueError):
            pass
    assert mc.merge_payload({"a": 1}, a=2, b=None) == {"a": 2}
    assert mc.merge_payload(None, x=1) == {"x": 1}
    assert mc.json_value(3) == 3
    assert mc.json_value('{"a": 1}') == {"a": 1}
    try:
        mc.json_value("{", "macro")
        raise AssertionError("expected invalid JSON to raise")
    except ValueError as exc:
        assert "macro" in str(exc)


def test_filename_sanitizer_and_path_containment():
    mc = skill_module("blender-mpfb-character", "_mpfb_common")
    cases = {
        "../escape": "escape",
        "/tmp/escape": "tmp_escape",
        "a/b": "a_b",
        "": "output",
        "CAM_FRONT": "CAM_FRONT",
    }
    for value, expected in cases.items():
        assert mc.sanitize_filename_component(value) == expected, value
    root = str(TMP / "mpfb_safe")
    path = mc.safe_output_path(root, "CAM_FRONT", "../escape", "shaded")
    assert os.path.abspath(path) == os.path.join(os.path.abspath(root), "CAM_FRONT_escape_shaded.png")
    assert os.path.commonpath([os.path.abspath(root), path]) == os.path.abspath(root)
    with_slash = mc.safe_output_path(root, "/tmp/escape", "v1", "silhouette")
    assert os.path.dirname(with_slash) == os.path.abspath(root)


def test_malformed_payloads_return_error():
    names = ["env_check", "generate_human", "setup_cameras",
             "render_views", "targets", "compare_silhouette"]
    for name in names:
        module = skill_module("blender-mpfb-character", name)
        for bad in ("not-json", "[1, 2]"):
            result = module.run(bad)
            assert isinstance(result, dict), (name, bad, result)
            assert result.get("ok") is False, (name, bad, result)


def test_invalid_numeric_inputs_fail_cleanly():
    compare = skill_module("blender-mpfb-character", "compare_silhouette")
    for payload, token in (
        ({"reference": "/x", "render": "/y", "size": 4}, "size"),
        ({"reference": "/x", "render": "/y", "erode": -1}, "erode"),
        ({"reference": "/x", "render": "/y", "bg_tolerance": 2.0}, "bg_tolerance"),
    ):
        result = compare.run(payload)
        assert result["ok"] is False and token in result["error"], (payload, result)
    render = skill_module("blender-mpfb-character", "render_views")
    assert "resolution" in render.run({"resolution": 0})["error"]
    assert "samples" in render.run({"resolution": 8, "samples": 0})["error"]
    assert "margin" in render.run({"resolution": 8, "margin": 0})["error"]
    setup = skill_module("blender-mpfb-character", "setup_cameras")
    assert "resolution" in setup.run({"resolution": 0})["error"]
    assert "margin" in setup.run({"margin": -1})["error"]


def test_robust_border_fit_residuals_use_final_keep_set():
    compare = skill_module("blender-mpfb-character", "compare_silhouette")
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
    coef, residual, keep = compare._robust_border_fit(rgb, border)
    ys, xs = np.nonzero(border)
    samples = rgb[ys, xs]
    nx = (xs.astype(np.float32) / (size - 1)) * 2.0 - 1.0
    ny = (ys.astype(np.float32) / (size - 1)) * 2.0 - 1.0
    design = compare._design_matrix(nx, ny)
    assert keep.sum() >= design.shape[1] + 8
    refit, _, _, _ = np.linalg.lstsq(design[keep], samples[keep], rcond=None)
    assert np.allclose(coef, refit, atol=1e-4)
    expected = np.linalg.norm(samples - design @ coef, axis=1)
    assert np.allclose(residual, expected, atol=1e-4)


def test_background_segmentation_recovers_synthetic_rectangle():
    compare = skill_module("blender-mpfb-character", "compare_silhouette")
    size = 200
    reference = np.ones((size, size, 4), dtype=np.float32)
    gradient = np.linspace(0.15, 0.85, size, dtype=np.float32)
    reference[:, :, 0] = gradient[None, :]
    reference[:, :, 1] = gradient[None, :]
    reference[:, :, 2] = gradient[None, :]
    reference[60:140, 70:130, 0] = 0.9
    reference[60:140, 70:130, 1] = 0.1
    reference[60:140, 70:130, 2] = 0.1
    render = np.zeros((size, size, 4), dtype=np.float32)
    render[60:140, 70:130, :3] = 1.0
    render[60:140, 70:130, 3] = 1.0
    ref_path, render_path = TMP / "mpfb_grad_ref.png", TMP / "mpfb_grad_render.png"
    _save_rgba_png(ref_path, reference)
    _save_rgba_png(render_path, render)
    result = compare.run(
        {"reference": str(ref_path), "render": str(render_path), "size": 64, "save_diff": False}
    )
    assert result["ok"] and result["iou"] > 0.9, result
    extraction = result["reference"]["extraction"]
    assert extraction["source"] == "background", extraction
    assert 0.02 < extraction["coverage"] < 0.95, extraction
    assert not any("failed" in warning for warning in result["warnings"]), result["warnings"]


def test_large_background_segmentation_returns_source_size():
    compare = skill_module("blender-mpfb-character", "compare_silhouette")
    height, width = 800, 1400
    pixels = np.zeros((height, width, 4), dtype=np.float32)
    pixels[..., 3] = 1.0
    gradient = np.linspace(0.1, 0.9, width, dtype=np.float32)
    pixels[..., 0] = gradient[None, :]
    pixels[..., 1] = gradient[None, :]
    pixels[..., 2] = gradient[None, :]
    pixels[200:600, 500:900, :3] = (0.9, 0.1, 0.1)
    mask, info = compare._segment_background(pixels)
    assert mask.shape == (height, width), mask.shape
    assert info["coverage"] > 0.0 and mask.any(), info


def test_setup_cameras_refuses_unowned_collection():
    setup = skill_module("blender-mpfb-character", "setup_cameras")
    human = _create_mesh("MPFBFakeHuman")
    collection = bpy.data.collections.new("REF_CAMERAS")
    bpy.context.scene.collection.children.link(collection)
    with patched(setup.mc, get_services=lambda: {}), \
         patched(setup.mc, get_human=lambda payload=None, required=True: human):
        result = setup.run({"object": human.name, "detail": []})
    assert result["ok"] is False and "REF_CAMERAS" in result["error"], result
    assert bpy.data.collections.get("REF_CAMERAS") is collection


def test_setup_cameras_refuses_unowned_pivot_and_camera():
    setup = skill_module("blender-mpfb-character", "setup_cameras")
    bx = skill_module("blender-mpfb-character", "_bpyx")
    human = _create_mesh("MPFBFakeHuman")
    collection = bpy.data.collections.new("REF_CAMERAS")
    bpy.context.scene.collection.children.link(collection)
    bx.tag(collection, "mpfb_character")
    pivot = bpy.data.objects.new("MPFB_CAM_PIVOT", None)
    collection.objects.link(pivot)
    pivot.location = (1.0, 2.0, 3.0)
    with patched(setup.mc, get_services=lambda: {}), \
         patched(setup.mc, get_human=lambda payload=None, required=True: human), \
         patched(setup.mc, evaluated_bbox=lambda obj, include_helpers=False: _bbox()):
        pivot_result = setup.run({"object": human.name, "detail": []})
        assert pivot_result["ok"] is False and "MPFB_CAM_PIVOT" in pivot_result["error"], pivot_result
        assert tuple(pivot.location) == (1.0, 2.0, 3.0)

        bpy.data.objects.remove(pivot, do_unlink=True)
        tagged_pivot = bpy.data.objects.new("MPFB_CAM_PIVOT", None)
        collection.objects.link(tagged_pivot)
        bx.tag(tagged_pivot, "mpfb_character")
        camera = bpy.data.objects.new("CAM_FRONT", None)
        collection.objects.link(camera)
        camera_result = setup.run({"object": human.name, "detail": []})
    assert camera_result["ok"] is False and "CAM_FRONT" in camera_result["error"], camera_result
    assert camera.parent is None and tuple(camera.location) == (0.0, 0.0, 0.0)


def test_owned_camera_rig_refreshes_without_duplicates():
    setup = skill_module("blender-mpfb-character", "setup_cameras")
    human = _create_mesh("MPFBFakeHuman")
    with patched(setup.mc, get_services=lambda: {}), \
         patched(setup.mc, get_human=lambda payload=None, required=True: human), \
         patched(setup.mc, evaluated_bbox=lambda obj, include_helpers=False: _bbox()):
        first = setup.run({"object": human.name, "detail": []})
        second = setup.run({"object": human.name, "detail": []})
    assert first["ok"] and second["ok"], (first, second)
    collections = [c for c in bpy.data.collections if c.name.startswith("REF_CAMERAS")]
    assert len(collections) == 1, collections
    cameras = [o for o in collections[0].objects if o.type == "CAMERA"]
    assert len(cameras) == 4, cameras
    lights = [o for o in bpy.data.objects if o.name == "MPFB_KEY_LIGHT"]
    assert len(lights) == 1, lights
    assert bpy.context.scene.camera is bpy.data.objects.get("CAM_FRONT")


def test_image_alpha_stats_reads_png_and_reports_size():
    render = skill_module("blender-mpfb-character", "render_views")
    path = TMP / "mpfb_alpha.png"
    rgba = np.zeros((10, 10, 4), dtype=np.float32)
    rgba[2:8, 3:9, 3] = 1.0
    _save_rgba_png(path, rgba)
    stats = render._image_alpha_stats(str(path))
    assert stats["size"] == [10, 10], stats
    assert stats["alpha_fraction"] > 0 and stats["bbox"][0] == 3, stats
    _save_rgba_png(path, np.zeros((10, 10, 4), dtype=np.float32))
    empty = render._image_alpha_stats(str(path))
    assert empty["size"] == [10, 10] and empty["alpha_fraction"] == 0.0, empty


def test_silhouette_material_never_reuses_preexisting():
    render = skill_module("blender-mpfb-character", "render_views")
    existing = bpy.data.materials.new("MPFB_SIL_OVERRIDE")
    existing.use_nodes = True
    before = len(existing.node_tree.nodes)
    material = render._silhouette_material()
    try:
        assert material is not existing
        assert material.name != "MPFB_SIL_OVERRIDE"
        assert len(existing.node_tree.nodes) == before
        assert material.get("_bas_created_by") == "mpfb_character:%s" % material.name
    finally:
        bpy.data.materials.remove(material)
        bpy.data.materials.remove(existing)


def _render_scene():
    bx = skill_module("blender-mpfb-character", "_bpyx")
    scene = bpy.context.scene
    collection = bpy.data.collections.new("REF_CAMERAS")
    scene.collection.children.link(collection)
    bx.tag(collection, "mpfb_character")
    camera_data = bpy.data.cameras.new("CAM_FRONT")
    camera = bpy.data.objects.new("CAM_FRONT", camera_data)
    collection.objects.link(camera)
    bx.tag(camera, "mpfb_character")
    human = _create_mesh("MPFBRenderHuman")
    return scene, camera, human


def test_render_failure_is_reported_and_state_restored():
    render = skill_module("blender-mpfb-character", "render_views")
    scene, camera, human = _render_scene()
    user_world = bpy.data.worlds.new("USER_WORLD")
    scene.world = user_world
    other_data = bpy.data.cameras.new("OTHER_CAM")
    other = bpy.data.objects.new("OTHER_CAM", other_data)
    scene.collection.objects.link(other)
    scene.camera = other
    scene.render.resolution_x = 321
    scene.render.resolution_y = 123
    scene.render.resolution_percentage = 50
    scene.render.film_transparent = True
    scene.render.filepath = "ORIGINAL"
    scene.view_settings.exposure = 1.25
    payload = {
        "object": human.name,
        "cameras": ["CAM_FRONT"],
        "output_dir": str(TMP / "mpfb_render_fail"),
        "resolution": 8,
        "samples": 1,
        "silhouette": False,
        "auto_frame": False,
    }
    with patched(render.mc, get_human=lambda payload=None, required=True: human):
        with patched(render, _render_still=lambda: {"CANCELLED"}):
            failed = render.run(payload)
        with patched(render, _render_still=_fake_render_writer()):
            success = render.run(payload)
    assert failed["ok"] is False, failed
    assert "CAM_FRONT" in failed["error"], failed
    assert "CAM_FRONT_shaded.png" in failed["error"], failed
    assert success["ok"], success
    assert scene.camera is other
    assert scene.world is user_world
    assert scene.render.resolution_x == 321
    assert scene.render.resolution_y == 123
    assert scene.render.resolution_percentage == 50
    assert scene.render.film_transparent is True
    assert scene.render.filepath == "ORIGINAL"
    assert abs(scene.view_settings.exposure - 1.25) < 1e-6
    assert bpy.data.worlds.get("MPFB_VERIFY_WORLD") is None
    path = success["renders"]["CAM_FRONT"]["shaded"]
    assert os.path.isfile(path) and os.path.getsize(path) > 0
    image = bpy.data.images.load(path, check_existing=False)
    try:
        assert list(image.size) == [8, 8]
    finally:
        bpy.data.images.remove(image)
    assert camera is not scene.camera


def test_render_output_paths_stay_inside_output_dir():
    render = skill_module("blender-mpfb-character", "render_views")
    scene, camera, human = _render_scene()
    output_dir = TMP / "mpfb_render_paths"
    payload = {
        "object": human.name,
        "cameras": ["CAM_FRONT"],
        "output_dir": str(output_dir),
        "resolution": 8,
        "samples": 1,
        "shaded": True,
        "silhouette": False,
        "auto_frame": False,
        "tag": "../escape",
    }
    with patched(render.mc, get_human=lambda payload=None, required=True: human), \
         patched(render, _render_still=_fake_render_writer()):
        result = render.run(payload)
    assert result["ok"], result
    path = result["renders"]["CAM_FRONT"]["shaded"]
    root = os.path.abspath(str(output_dir))
    assert os.path.dirname(path) == root, path
    assert os.path.commonpath([root, os.path.abspath(path)]) == root
    assert "escape" in os.path.basename(path) and ".." not in os.path.basename(path)
    assert not (TMP / "CAM_FRONT_escape_shaded.png").exists()
    bad = dict(payload, cameras=["../escape"])
    with patched(render.mc, get_human=lambda payload=None, required=True: human):
        escaped = render.run(bad)
    assert escaped["ok"] is False and "not found" in escaped["error"], escaped


def test_render_refuses_unowned_key_light():
    render = skill_module("blender-mpfb-character", "render_views")
    scene, camera, human = _render_scene()
    light = bpy.data.objects.new("MPFB_KEY_LIGHT", None)
    scene.collection.objects.link(light)
    payload = {
        "object": human.name,
        "cameras": ["CAM_FRONT"],
        "output_dir": str(TMP / "mpfb_render_light"),
        "resolution": 8,
        "samples": 1,
        "silhouette": False,
        "auto_frame": False,
    }
    with patched(render.mc, get_human=lambda payload=None, required=True: human), \
         patched(render, _render_still=_fake_render_writer()):
        result = render.run(payload)
    assert result["ok"] is False and "MPFB_KEY_LIGHT" in result["error"], result
    assert light.parent is None


def test_render_refuses_unowned_key_light_data():
    render = skill_module("blender-mpfb-character", "render_views")
    bx = skill_module("blender-mpfb-character", "_bpyx")
    scene, camera, human = _render_scene()
    light_data = bpy.data.lights.new("UNOWNED_KEY_DATA", "SUN")
    light = bpy.data.objects.new("MPFB_KEY_LIGHT", light_data)
    scene.collection.objects.link(light)
    bx.tag(light, "mpfb_character")
    original_energy = light_data.energy
    payload = {
        "object": human.name,
        "cameras": ["CAM_FRONT"],
        "output_dir": str(TMP / "mpfb_render_light_data"),
        "resolution": 8,
        "samples": 1,
        "silhouette": False,
        "auto_frame": False,
    }
    with patched(render.mc, get_human=lambda payload=None, required=True: human), \
         patched(render, _render_still=_fake_render_writer()):
        result = render.run(payload)
    assert result["ok"] is False and "MPFB_KEY_LIGHT" in result["error"], result
    assert light.data is light_data and light_data.energy == original_energy, light_data.energy


def test_render_refuses_unowned_camera_rig():
    render = skill_module("blender-mpfb-character", "render_views")
    bx = skill_module("blender-mpfb-character", "_bpyx")
    human = _create_mesh("MPFBRenderHuman")
    scene = bpy.context.scene
    collection = bpy.data.collections.new("REF_CAMERAS")
    scene.collection.children.link(collection)
    camera = bpy.data.objects.new("CAM_FRONT", bpy.data.cameras.new("CAM_FRONT"))
    collection.objects.link(camera)
    payload = {
        "object": human.name,
        "cameras": ["CAM_FRONT"],
        "output_dir": str(TMP / "mpfb_render_unowned"),
        "resolution": 8,
        "samples": 1,
        "silhouette": False,
        "auto_frame": False,
    }
    with patched(render.mc, get_human=lambda payload=None, required=True: human):
        unowned_collection = render.run(payload)
        bx.tag(collection, "mpfb_character")
        unowned_camera = render.run(payload)
    assert unowned_collection["ok"] is False, unowned_collection
    assert "REF_CAMERAS" in unowned_collection["error"], unowned_collection
    assert unowned_camera["ok"] is False, unowned_camera
    assert "CAM_FRONT" in unowned_camera["error"], unowned_camera
    assert "not created by this skill" in unowned_camera["error"], unowned_camera


def test_get_services_reports_disabled_mpfb():
    mc = skill_module("blender-mpfb-character", "_mpfb_common")
    try:
        mc.import_mpfb()
    except ImportError as exc:
        raise Skip("MPFB is not installed: %s" % exc) from exc
    try:
        services = mc.get_services()
    except RuntimeError as exc:
        assert "not enabled" in str(exc), exc
    else:
        assert services["HumanService"] is not None


def test_get_services_fallback_and_unrelated_errors():
    mc = skill_module("blender-mpfb-character", "_mpfb_common")
    fake_module = types.SimpleNamespace(__name__="fake_mpfb", __file__="fake")
    disabled = TypeError("'NoneType' object is not subscriptable")

    def raising(exc):
        def _raise(name):
            raise exc
        return _raise

    fake_importlib = types.SimpleNamespace(import_module=raising(disabled))
    with patched(mc, import_mpfb=lambda: fake_module), \
         patched(mc, _mpfb_registered=lambda module: None), \
         patched(mc, importlib=fake_importlib):
        try:
            mc.get_services()
            raise AssertionError("expected the disabled-MPFB error")
        except RuntimeError as exc:
            assert "not enabled" in str(exc), exc

    fake_importlib = types.SimpleNamespace(import_module=raising(ValueError("boom")))
    with patched(mc, import_mpfb=lambda: fake_module), \
         patched(mc, _mpfb_registered=lambda module: None), \
         patched(mc, importlib=fake_importlib):
        try:
            mc.get_services()
            raise AssertionError("expected the unrelated error to propagate")
        except ValueError as exc:
            assert "boom" in str(exc)


def test_env_check_check_helper_and_unit_test_operator():
    env = skill_module("blender-mpfb-character", "env_check")
    passed = env._check("ok", lambda: {"value": 1})
    assert passed["ok"] and passed["detail"] == {"value": 1}
    failed = env._check("failed", lambda: {"ok": False, "status": "failed"})
    assert failed["ok"] is False and failed["detail"]["status"] == "failed"
    skipped = env._check("skipped", lambda: {"ok": True, "status": "skipped"})
    assert skipped["ok"] and skipped["detail"]["status"] == "skipped"
    raised = env._check("raised", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert raised["ok"] is False and "RuntimeError" in raised["error"]

    old_pytest = sys.modules.get("pytest")
    sys.modules["pytest"] = types.ModuleType("pytest")

    class FakeWindow:
        def __init__(self, scene):
            self.scene = scene

    try:
        scene = bpy.context.scene
        canceled = env._run_unit_tests(
            window=FakeWindow(scene), operator=lambda: {"CANCELLED"}
        )
        assert canceled["ok"] is False and canceled["status"] == "failed", canceled
        finished = env._run_unit_tests(
            window=FakeWindow(scene), operator=lambda: {"FINISHED"}
        )
        assert finished["ok"] and finished["status"] == "ran", finished
        try:
            env._run_unit_tests(
                window=FakeWindow(scene),
                operator=lambda: (_ for _ in ()).throw(RuntimeError("boom")),
            )
            raise AssertionError("expected the operator error to propagate")
        except RuntimeError:
            pass
        assert bpy.data.scenes.get("MPFB_ENVCHECK_SCRATCH") is None
    finally:
        if old_pytest is None:
            sys.modules.pop("pytest", None)
        else:
            sys.modules["pytest"] = old_pytest


def test_env_check_overall_status_reflects_self_test():
    env = skill_module("blender-mpfb-character", "env_check")
    original_interfaces = env._interface_checks
    original_tests = env._run_unit_tests
    try:
        env._interface_checks = lambda: {"ok": True}
        env._run_unit_tests = lambda: {"ok": False, "status": "failed"}
        failed = env.run({"unit_tests": True})
        env._run_unit_tests = lambda: {"ok": True, "status": "skipped"}
        skipped = env.run({"unit_tests": True})
    finally:
        env._interface_checks = original_interfaces
        env._run_unit_tests = original_tests
    assert failed["ok"] is False, failed
    check = next(c for c in failed["checks"] if c["name"] == "mpfb_unit_tests")
    assert check["ok"] is False and check["detail"]["status"] == "failed", check
    assert skipped["ok"] is True, skipped


def test_env_check_reports_mpfb_services_and_targets():
    _skip_without_mpfb()
    env = skill_module("blender-mpfb-character", "env_check")
    result = env.run({"unit_tests": False})
    assert result["ok"], result
    checks = {check["name"]: check for check in result["checks"]}
    assert {"bpy", "numpy", "mpfb_interfaces"} <= set(checks), result
    interfaces = checks["mpfb_interfaces"]
    assert interfaces["ok"] and interfaces["detail"]["target_total"] > 0, interfaces


def test_generate_human_and_tune_macro_and_detail_target():
    _skip_without_mpfb()
    generate = skill_module("blender-mpfb-character", "generate_human")
    created = generate.run({"name": "MPFBTestHuman", "scale": 0.1, "replace": True,
                            "macro": {"gender": 0.6, "height": 0.55}})
    assert created["ok"] and created["object"] == "MPFBTestHuman", created
    assert created["stats"]["vertices"] > 0 and created["stats"]["shapekeys"] > 0, created
    assert abs(created["applied_macro"]["gender"] - 0.6) < 0.05, created["applied_macro"]

    targets = skill_module("blender-mpfb-character", "targets")
    stats = targets.run({"op": "get", "object": "MPFBTestHuman"})
    assert stats["ok"], stats
    assert abs(stats["stats"]["macros"]["gender"] - created["applied_macro"]["gender"]) < 1e-6, stats

    listing = targets.run({"op": "list", "region": "nose", "limit": 99}, limit=1)
    assert listing["ok"] and listing["count"] > 1 and len(listing["names"]) == 1, listing
    target = listing["names"][0]
    changed = targets.run({"op": "target", "object": "MPFBTestHuman", "target": target, "value": 0.4})
    assert changed["ok"] and changed["object"] == "MPFBTestHuman", changed
    assert changed["delta"]["shapekeys"] == 1, changed["delta"]
    entry = next(item for item in changed["after"]["detail_targets"] if item["target"] == target)
    assert abs(entry["value"] - 0.4) < 1e-4, entry


def test_expression_by_name_without_object():
    _skip_without_mpfb()
    generate = skill_module("blender-mpfb-character", "generate_human")
    created = generate.run({"name": "MPFBExpressionHuman", "scale": 0.1, "replace": True})
    assert created["ok"], created
    targets = skill_module("blender-mpfb-character", "targets")
    by_name = targets.run({"op": "expression", "name": "mouth-open", "value": 0.5})
    assert by_name["ok"] and by_name["object"] == "MPFBExpressionHuman", by_name
    assert by_name["changes"][0]["expression"] == "mouth-open", by_name
    missing = targets.run({"op": "expression", "object": "NoSuchHuman", "name": "mouth-open", "value": 0.5})
    assert missing["ok"] is False and "No object named" in missing["error"], missing
