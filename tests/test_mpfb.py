import os

import bpy
import numpy as np
from run_all import TMP, Skip, skill_module


def _skip_without_mpfb():
    try:
        mpfb = __import__("bl_ext.blender_org.mpfb", fromlist=["VERSION"])
        __import__(mpfb.__name__ + ".services", fromlist=["HumanService"])
    except Exception as exc:
        raise Skip("MPFB add-on not enabled: %s" % exc) from exc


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
    image = bpy.data.images.new("MPFB_MASK", width=size, height=size, alpha=True)
    image.pixels.foreach_set(rgba.ravel())
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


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

    targets = skill_module("blender-mpfb-character", "targets")
    stats = targets.run({"op": "get", "object": "MPFBTestHuman"})
    assert stats["ok"] and stats["stats"]["macros"]["gender"] == created["applied_macro"]["gender"], stats

    listing = targets.run({"op": "list", "region": "nose", "limit": 99}, limit=1)
    assert listing["ok"] and listing["count"] > 1 and len(listing["names"]) == 1, listing
    target = listing["names"][0]
    changed = targets.run({"op": "target", "object": "MPFBTestHuman", "target": target, "value": 0.4})
    assert changed["ok"] and changed["object"] == "MPFBTestHuman", changed
    assert changed["after"]["shapekeys"] >= changed["before"]["shapekeys"], changed
