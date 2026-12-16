import contextlib
import sys
import types

import bpy
from run_all import ROOT, Skip, skill_module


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


def test_malformed_payloads_return_error():
    names = ["env_check", "generate_human", "targets", "measure_human"]
    for name in names:
        module = skill_module("blender-mpfb-character", name)
        for bad in ("not-json", "[1, 2]"):
            result = module.run(bad)
            assert isinstance(result, dict), (name, bad, result)
            assert result.get("ok") is False, (name, bad, result)


def test_measure_human_invalid_inputs():
    _skip_without_mpfb()
    measure = skill_module("blender-mpfb-character", "measure_human")
    result = measure.run({"regions": ["nose"]})
    assert result["ok"] is False and "Unknown region" in result["error"], result
    result = measure.run({"regions": 5})
    assert result["ok"] is False and "regions" in result["error"], result
    result = measure.run({"object": "NoSuchHuman"})
    assert result["ok"] is False and "No object named" in result["error"], result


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


def test_env_check_reports_mpfb_services_and_targets_without_engine_claims():
    _skip_without_mpfb()
    env = skill_module("blender-mpfb-character", "env_check")
    result = env.run({"unit_tests": False})
    assert result["ok"], result
    checks = {check["name"]: check for check in result["checks"]}
    assert {"bpy", "numpy", "mpfb_interfaces"} <= set(checks), result
    assert set(checks["bpy"]["detail"]) == {"version"}, checks["bpy"]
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
    assert "measure_human" in created["next"]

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


def test_measure_human_returns_measurements_and_region_boxes():
    _skip_without_mpfb()
    generate = skill_module("blender-mpfb-character", "generate_human")
    created = generate.run({"name": "MPFBMeasureHuman", "scale": 0.1, "replace": True,
                            "macro": {"gender": 0.5, "height": 0.55}})
    assert created["ok"], created
    measure = skill_module("blender-mpfb-character", "measure_human")
    regions = ["face", "torso", "hands", "hand_l", "hand_r"]
    result = measure.run({"object": "MPFBMeasureHuman", "regions": regions})
    assert result["ok"], result
    assert result["object"] == "MPFBMeasureHuman"
    height = result["body_height"]
    assert 1.2 < height < 2.3, height
    assert result["bbox"]["dimensions"][2] == height
    measurements = result["measurements"]
    for key in (
        "head_height", "head_height_ratio", "shoulder_width", "shoulder_width_ratio",
        "hip_width", "hip_width_ratio", "leg_length", "leg_length_ratio",
    ):
        assert measurements[key] is not None and measurements[key] > 0, (key, result)
        assert result[key] == measurements[key]
    assert measurements["head_height"] < height * 0.3
    assert measurements["shoulder_width"] < result["bbox"]["dimensions"][0] * 0.8
    assert measurements["hip_width"] < result["bbox"]["dimensions"][1] * 1.5
    assert abs(measurements["head_height_ratio"] - measurements["head_height"] / height) < 1e-4
    assert result["ratios"]["leg_length"] == measurements["leg_length_ratio"]
    assert result["units"] and "head_height" in result["definitions"]
    assert result["warnings"] == [], result["warnings"]
    assert set(result["regions"]) == set(regions)
    for region in regions:
        box = result["regions"][region]
        for key in ("min", "max", "center", "dimensions"):
            assert len(box[key]) == 3, (region, key, box)
        assert box["vertices"] > 0 and box["max"][2] >= box["min"][2], box
    assert result["regions"]["hand_l"]["center"][0] > 0
    assert result["regions"]["hand_r"]["center"][0] < 0
    default = measure.run({"object": "MPFBMeasureHuman"})
    assert default["ok"] and set(default["regions"]) == set(regions), default


def test_measure_human_handles_missing_optional_groups():
    _skip_without_mpfb()
    generate = skill_module("blender-mpfb-character", "generate_human")
    created = generate.run({"name": "MPFBGroupHuman", "scale": 0.1, "replace": True})
    assert created["ok"], created
    human = bpy.data.objects["MPFBGroupHuman"]
    human.vertex_groups.remove(human.vertex_groups["joint-jaw"])
    human.vertex_groups.remove(human.vertex_groups["joint-l-shoulder"])
    measure = skill_module("blender-mpfb-character", "measure_human")
    result = measure.run({"object": "MPFBGroupHuman", "regions": []})
    assert result["ok"], result
    assert result["measurements"]["head_height"] is None
    assert result["measurements"]["shoulder_width"] is None
    assert "joint-jaw" in result["missing_groups"]
    assert any("joint-jaw" in warning for warning in result["warnings"]), result["warnings"]
    assert any("shoulder" in warning for warning in result["warnings"]), result["warnings"]
    human.vertex_groups.remove(human.vertex_groups["joint-neck"])
    failed = measure.run({"object": "MPFBGroupHuman", "regions": ["torso"]})
    assert failed["ok"] is False and "joint-neck" in failed["error"], failed
    fallback = measure.run({"object": "MPFBGroupHuman", "regions": ["face"]})
    assert fallback["ok"], fallback
    assert "face" in fallback["regions"]


def test_mpfb_skill_no_longer_exposes_reference_tools():
    scripts = ROOT / "skills" / "blender-mpfb-character" / "scripts"
    for name in ("setup_cameras.py", "render_views.py", "compare_silhouette.py"):
        assert not (scripts / name).exists(), name
    assert not (ROOT / "skills" / "blender-mpfb-character" / "references" / "verification.md").exists()
    skill_text = (ROOT / "skills" / "blender-mpfb-character" / "SKILL.md").read_text("utf-8")
    assert "blender-reference-fidelity" in skill_text
    for removed in ("setup_cameras", "render_views", "compare_silhouette"):
        assert removed not in skill_text, removed
    for script in scripts.glob("*.py"):
        content = script.read_text("utf-8")
        assert "import _reference_common" not in content
        assert "import reference_probe" not in content
