"""Render generic orthographic views and paired reference comparison sheets.

Payload::

    {
      "spec": "/abs/path/reference_spec.json",
      "objects": ["Body", "Hat", "Coat"],
      "views": ["front", "left"],
      "focus_box": {"min": [-0.5, -0.4, 0.0], "max": [0.5, 0.4, 1.8]},
      "output_dir": "/abs/path/compare",
      "resolution": 1024,
      "samples": 16,
      "passes": ["shaded", "clay", "silhouette"],
      "tag": "v1",
      "margin": 1.10
    }

Pass ``spec`` (or ``reference`` for a simple one-view compare) and the exact
assembled object names. The tool creates only temporary camera, light, world and
override material data with unique names, hides non-selected renderable objects
only during rendering, restores every scene setting and temporary object in
``finally``, and never creates persistent ``REF_CAMERAS`` objects. Each view
writes full-resolution ``shaded``, ``clay`` and ``silhouette`` PNGs, an optional
reference crop and diff, a per-view comparison JSON for ``fidelity_gate``, and a
paired contact sheet overview. IoU and profiles never replace full-resolution
visual review of facial features, trim and materials.

Usage:
  run_in_blender.py --blend assembled.blend --tool render_compare -- --spec /abs/spec.json --objects Body Hat Coat --output-dir /abs/compare --tag v1
  Blender Lab MCP: import render_compare; result = render_compare.run({"spec": spec, "objects": ["Body"], "output_dir": out})
"""

import json
import math
import os
import sys
import time
import uuid

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _reference_common as rc  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402
from mathutils import Euler, Vector  # noqa: E402

RENDERABLE = {"MESH", "CURVE", "SURFACE", "FONT"}
VIEW_AXES = {
    "front": Vector((0.0, -1.0, 0.0)),
    "back": Vector((0.0, 1.0, 0.0)),
    "left": Vector((-1.0, 0.0, 0.0)),
    "right": Vector((1.0, 0.0, 0.0)),
}
PASS_NAMES = ("shaded", "clay", "silhouette")


def _unique_name(prefix, kind="object"):
    token = uuid.uuid4().hex[:10]
    base = "_RF_%s_%s" % (prefix, token)
    name = base
    counter = 1
    collections = {
        "object": bpy.data.objects,
        "camera": bpy.data.cameras,
        "light": bpy.data.lights,
        "world": bpy.data.worlds,
        "material": bpy.data.materials,
    }
    collection = collections.get(kind, bpy.data.objects)
    while name in collection:
        counter += 1
        name = "%s_%02d" % (base, counter)
    return name


def _make_material_name(prefix):
    return _unique_name(prefix, "material")


def _make_camera(scene, name):
    data = bpy.data.cameras.new(name)
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    return obj


def _make_sun(scene, name):
    data = bpy.data.lights.new(name, "SUN")
    obj = bpy.data.objects.new(name, data)
    scene.collection.objects.link(obj)
    return obj


def _make_world(name):
    world = bpy.data.worlds.new(name)
    world.use_nodes = True
    nodes = world.node_tree.nodes
    background = nodes.get("Background")
    if background is None:
        background = nodes.new("ShaderNodeBackground")
        output = nodes.get("World Output") or nodes.new("ShaderNodeOutputWorld")
        world.node_tree.links.new(background.outputs[0], output.inputs[0])
    background.inputs[0].default_value = (0.08, 0.08, 0.10, 1.0)
    background.inputs[1].default_value = 1.0
    return world, background


def _make_emission_material(name):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    emission.inputs["Strength"].default_value = 1.0
    material.node_tree.links.new(emission.outputs[0], output.inputs[0])
    material.diffuse_color = (1.0, 1.0, 1.0, 1.0)
    return material


def _make_clay_material(name):
    material = bpy.data.materials.new(name)
    material.use_nodes = True
    nodes = material.node_tree.nodes
    bsdf = next((node for node in nodes if node.type == "BSDF_PRINCIPLED"), None)
    output = next((node for node in nodes if node.type == "OUTPUT_MATERIAL"), None)
    if bsdf is None:
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    if output is None:
        output = nodes.new("ShaderNodeOutputMaterial")
    if not bsdf.outputs[0].links:
        material.node_tree.links.new(bsdf.outputs[0], output.inputs[0])
    bsdf.inputs["Base Color"].default_value = (0.55, 0.55, 0.55, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.75
    bsdf.inputs["Metallic"].default_value = 0.0
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.25
    material.diffuse_color = (0.55, 0.55, 0.55, 1.0)
    material.roughness = 0.75
    material.metallic = 0.0
    return material


def _place_camera(camera, center, axis, ortho_scale, max_dimension):
    distance = max(max_dimension * 2.0, 2.0)
    location = center + axis * distance
    camera.location = location
    direction = (center - location).normalized()
    camera.rotation_mode = "XYZ"
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = max(ortho_scale, 1e-4)
    camera.data.clip_start = max(0.001, distance - max_dimension - 1.0)
    camera.data.clip_end = distance + max_dimension + 1.0
    bpy.context.view_layer.update()
    return {
        "location": [round(float(v), 5) for v in camera.location],
        "rotation_euler": [round(float(v), 5) for v in camera.rotation_euler],
        "ortho_scale": round(float(camera.data.ortho_scale), 5),
        "distance": round(float(distance), 5),
    }


def _aim_sun(light, camera, offset_degrees=(0.0, 0.0), energy=3.5, angle_degrees=12.0):
    rotation = camera.matrix_world.to_quaternion()
    if offset_degrees != (0.0, 0.0):
        offset = Euler(
            (math.radians(offset_degrees[0]), math.radians(offset_degrees[1]), 0.0), "XYZ"
        ).to_quaternion()
        rotation = rotation @ offset
    light.rotation_mode = "XYZ"
    light.rotation_euler = rotation.to_euler()
    light.data.energy = float(energy)
    light.data.angle = math.radians(float(angle_degrees))


def _snapshot(scene, view_layer):
    render = scene.render
    image_settings = render.image_settings
    state = {
        "engine": render.engine,
        "resolution_x": render.resolution_x,
        "resolution_y": render.resolution_y,
        "resolution_percentage": render.resolution_percentage,
        "film_transparent": render.film_transparent,
        "filepath": render.filepath,
        "image_format": image_settings.file_format,
        "color_mode": image_settings.color_mode,
        "media_type": getattr(image_settings, "media_type", None),
        "camera": scene.camera,
        "world": scene.world,
        "view_transform": scene.view_settings.view_transform,
        "look": scene.view_settings.look,
        "exposure": scene.view_settings.exposure,
        "gamma": scene.view_settings.gamma,
        "eevee_samples": getattr(getattr(scene, "eevee", None), "taa_render_samples", None),
        "material_override": getattr(view_layer, "material_override", None),
        "use_border": render.use_border,
        "use_compositing": render.use_compositing,
        "use_sequencer": render.use_sequencer,
        "hide_render": [(obj, obj.hide_render) for obj in scene.objects],
    }
    return state


def _assign(target, attribute, value):
    try:
        setattr(target, attribute, value)
    except Exception:
        pass


def _restore(scene, view_layer, state):
    for obj, value in state.get("hide_render", []):
        _assign(obj, "hide_render", value)
    if hasattr(view_layer, "material_override"):
        _assign(view_layer, "material_override", state.get("material_override"))
    render = scene.render
    image_settings = render.image_settings
    if "engine" in state:
        _assign(render, "engine", state["engine"])
    for key in (
        "resolution_x",
        "resolution_y",
        "resolution_percentage",
        "film_transparent",
        "filepath",
    ):
        if key in state:
            _assign(render, key, state[key])
    if state.get("media_type") is not None and hasattr(image_settings, "media_type"):
        _assign(image_settings, "media_type", state["media_type"])
    if "image_format" in state:
        _assign(image_settings, "file_format", state["image_format"])
    if "color_mode" in state:
        _assign(image_settings, "color_mode", state["color_mode"])
    if "use_border" in state:
        _assign(render, "use_border", state["use_border"])
    if "use_compositing" in state:
        _assign(render, "use_compositing", state["use_compositing"])
    if "use_sequencer" in state:
        _assign(render, "use_sequencer", state["use_sequencer"])
    if "camera" in state:
        _assign(scene, "camera", state["camera"])
    if "world" in state:
        _assign(scene, "world", state["world"])
    for key, attr in (
        ("view_transform", "view_transform"),
        ("look", "look"),
        ("exposure", "exposure"),
        ("gamma", "gamma"),
    ):
        if key in state:
            _assign(scene.view_settings, attr, state[key])
    if state.get("eevee_samples") is not None and hasattr(getattr(scene, "eevee", None), "taa_render_samples"):
        _assign(scene.eevee, "taa_render_samples", state["eevee_samples"])


def _render_still():
    return bpy.ops.render.render(write_still=True)


def _verify_render(path, resolution, view, pass_name):
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise RuntimeError(
            "view %s: %s render output is missing or empty: %s" % (view, pass_name, path)
        )
    try:
        size = rc.image_size(path)
    except Exception as exc:
        raise RuntimeError(
            "view %s: %s render output is not a readable image: %s (%s)"
            % (view, pass_name, path, exc)
        ) from exc
    if size[0] != resolution or size[1] != resolution:
        raise RuntimeError(
            "view %s: %s render output %s is %dx%d, expected %dx%d"
            % (view, pass_name, path, size[0], size[1], resolution, resolution)
        )


def _resolve_names(value, name):
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.startswith("["):
            parsed = rc.json_value(stripped, name)
        else:
            parsed = [value]
    else:
        parsed = value
    if not isinstance(parsed, (list, tuple)) or not parsed:
        raise ValueError("%s must be a non-empty list" % name)
    names = []
    for item in parsed:
        if not isinstance(item, str) or not item:
            raise ValueError("%s entries must be non-empty object names" % name)
        names.append(item)
    return list(dict.fromkeys(names))


def _resolve_passes(value):
    if value is None:
        return list(PASS_NAMES)
    if isinstance(value, str):
        if value.strip().startswith("["):
            value = rc.json_value(value, "passes")
        else:
            value = [value]
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("passes must be a non-empty list")
    ordered = []
    for item in value:
        if not isinstance(item, str) or item not in PASS_NAMES:
            raise ValueError(
                "Unknown pass %r. Use shaded, clay or silhouette." % (item,)
            )
        if item not in ordered:
            ordered.append(item)
    return ordered


def _validate_focus_box(value):
    if not isinstance(value, dict):
        raise ValueError("focus_box must be {\"min\": [x, y, z], \"max\": [x, y, z]}")
    for key in ("min", "max"):
        vec = value.get(key)
        if not isinstance(vec, (list, tuple)) or len(vec) != 3:
            raise ValueError("focus_box.%s must have three numbers" % key)
        for number in vec:
            if isinstance(number, bool) or not isinstance(number, (int, float)):
                raise ValueError("focus_box.%s must contain numbers" % key)
            if not math.isfinite(float(number)):
                raise ValueError("focus_box.%s must be finite" % key)
    low = [float(number) for number in value["min"]]
    high = [float(number) for number in value["max"]]
    for axis in range(3):
        if low[axis] > high[axis]:
            raise ValueError("focus_box min must not exceed max on axis %d" % axis)
    return low, high


def _selected_objects(scene, value):
    names = _resolve_names(value, "objects")
    if names is not None:
        objects = []
        for name in names:
            obj = bpy.data.objects.get(name)
            if obj is None:
                raise ValueError("Object %r not found" % name)
            if obj.type not in RENDERABLE:
                raise ValueError(
                    "Object %r has type %s and is not a renderable mesh, curve, surface or font"
                    % (name, obj.type)
                )
            objects.append(obj)
        return objects
    bpy.context.view_layer.update()
    objects = [
        obj
        for obj in bpy.context.view_layer.objects
        if obj.type in RENDERABLE and obj.visible_get() and not obj.hide_render
    ]
    objects = list(dict.fromkeys(objects))
    if not objects:
        raise ValueError(
            "No visible renderable objects found; pass objects=[...] explicitly"
        )
    return objects


def _evaluated_bounds(objects):
    bpy.context.view_layer.update()
    depsgraph = bpy.context.evaluated_depsgraph_get()
    low = np.full(3, np.inf, dtype=np.float64)
    high = np.full(3, -np.inf, dtype=np.float64)
    found = False
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        points = []
        try:
            mesh = evaluated.to_mesh()
            try:
                if len(mesh.vertices):
                    world = evaluated.matrix_world
                    points = [world @ vertex.co for vertex in mesh.vertices]
            finally:
                evaluated.to_mesh_clear()
        except Exception:
            points = []
        if not points:
            try:
                world = evaluated.matrix_world
                points = [world @ Vector(corner) for corner in evaluated.bound_box]
            except Exception:
                points = []
        for point in points:
            found = True
            low = np.minimum(low, [point.x, point.y, point.z])
            high = np.maximum(high, [point.x, point.y, point.z])
    if not found:
        raise ValueError("Selected objects have no evaluated geometry")
    return low, high


def _bbox_dict(low, high):
    dimensions = high - low
    center = (low + high) * 0.5
    return {
        "min": [round(float(v), 5) for v in low],
        "max": [round(float(v), 5) for v in high],
        "center": [round(float(v), 5) for v in center],
        "dimensions": [round(float(v), 5) for v in dimensions],
    }


def _view_extents(dimensions, axis):
    if abs(axis.x) > 0.5:
        return dimensions[1], dimensions[2]
    return dimensions[0], dimensions[2]


def _load_spec(spec_value):
    spec_path = rc.resolve_path(str(spec_value))
    if not os.path.isfile(spec_path):
        raise ValueError("Spec not found: %s" % spec_path)
    with open(spec_path, "r", encoding="utf-8") as stream:
        data = json.load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("views"), dict):
        raise ValueError("spec must be a JSON object with a views mapping")
    return spec_path, data, os.path.dirname(spec_path)


def _palette_boxes(view_data):
    regions = {}
    palette = view_data.get("palette")
    if isinstance(palette, dict):
        for name, entry in palette.items():
            if isinstance(entry, dict) and "box" in entry:
                regions[name] = rc.validate_normalized_box(entry["box"], "palette.%s" % name)
            elif isinstance(entry, (list, tuple)):
                regions[name] = rc.validate_normalized_box(entry, "palette.%s" % name)
    extra = view_data.get("palette_regions")
    if isinstance(extra, dict):
        for name, box in extra.items():
            if name not in regions:
                regions[name] = rc.validate_normalized_box(box, "palette_regions.%s" % name)
    return regions


def _prepare_reference(view_data, spec_dir, bg_tolerance):
    reference_value = view_data.get("reference")
    if not reference_value:
        return None
    reference_path = rc.resolve_path(str(reference_value), base=spec_dir)
    if not os.path.isfile(reference_path):
        raise ValueError("Reference image not found: %s" % reference_path)
    pixels_top, source_size = rc.load_rgba_top(reference_path)
    crop_box = view_data.get("crop")
    if crop_box is not None:
        normalized = rc.validate_normalized_box(crop_box, "spec crop")
        height, width = pixels_top.shape[:2]
        px0, py0, px1, py1 = rc.normalized_box_to_pixels(normalized, width, height)
        pixels_top = pixels_top[py0:py1, px0:px1, :].copy()
    height, width = pixels_top.shape[:2]
    mask = None
    mask_source = None
    mask_warning = None
    mask_value = view_data.get("mask")
    if mask_value:
        mask_path = rc.resolve_path(str(mask_value), base=spec_dir)
        if os.path.isfile(mask_path):
            mask_pixels, _ = rc.load_rgba_top(mask_path)
            if mask_pixels.shape[:2] == (height, width):
                mask = mask_pixels[:, :, 3] > 0.5
                mask_source = "probe_mask"
            else:
                mask_source = "mask_size_mismatch"
        else:
            mask_warning = "Spec mask not found: %s; re-segmented reference" % mask_path
    warnings = []
    if mask_warning:
        warnings.append(mask_warning)
    if mask is None:
        mask, info = rc.mask_from_pixels(pixels_top, "auto", bg_tolerance)
        mask_source = info.get("source", "auto")
    elif mask_source == "mask_size_mismatch":
        warnings.append("spec mask size did not match cropped reference; re-segmented reference")
    if mask_source == "probe_mask":
        alpha = mask[..., None].astype(np.float32)
        compare_pixels = np.concatenate(
            [np.clip(pixels_top[:, :, :3], 0.0, 1.0), alpha], axis=2
        )[::-1].copy()
        reference_mode = "alpha"
    else:
        compare_pixels = pixels_top[::-1].copy()
        reference_mode = "auto"
    return {
        "path": reference_path,
        "pixels_top": pixels_top,
        "size": [width, height],
        "source_size": list(source_size),
        "mask": mask,
        "mask_source": mask_source,
        "compare_pixels": compare_pixels,
        "reference_mode": reference_mode,
        "palette_boxes": _palette_boxes(view_data),
        "warnings": warnings,
    }


def _prepare_simple_reference(reference_value, bg_tolerance):
    reference_path = rc.resolve_path(str(reference_value))
    if not os.path.isfile(reference_path):
        raise ValueError("Reference image not found: %s" % reference_path)
    pixels_top, source_size = rc.load_rgba_top(reference_path)
    height, width = pixels_top.shape[:2]
    mask, info = rc.mask_from_pixels(pixels_top, "auto", bg_tolerance)
    return {
        "path": reference_path,
        "pixels_top": pixels_top,
        "size": [width, height],
        "source_size": list(source_size),
        "mask": mask,
        "mask_source": info.get("source", "auto"),
        "compare_pixels": pixels_top[::-1].copy(),
        "reference_mode": "auto",
        "palette_boxes": {},
        "warnings": [],
    }


def _crop_rgba(pixels_top, bbox):
    if bbox is None:
        return pixels_top.copy()
    x0, y0, x1, y1 = bbox
    return pixels_top[y0 : y1 + 1, x0 : x1 + 1, :].copy()


def _reference_crop_panel(reference, path):
    pixels = reference["pixels_top"]
    mask = reference["mask"]
    bbox = rc.mask_bbox(mask)
    cropped = _crop_rgba(pixels, bbox)
    height, width = cropped.shape[:2]
    panel = np.zeros((height, width, 4), dtype=np.float32)
    panel[:, :, :3] = np.clip(cropped[:, :, :3], 0.0, 1.0)
    panel[:, :, 3] = 1.0
    rc.save_rgba_top(path, panel)
    return panel


def _load_rgba_top_safe(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        pixels, _ = rc.load_rgba_top(path)
        return pixels
    except Exception:
        return None


def _silhouette_mask(path):
    pixels = _load_rgba_top_safe(path)
    if pixels is None:
        return None
    return pixels[:, :, 3] > 0.5


def _compare_with_reference(reference, silhouette_path, payload, view_data, view_name):
    silhouette_pixels, silhouette_size = rc.load_rgba(silhouette_path)
    profile_samples = payload.get("profile_samples")
    if profile_samples is None:
        recorded = None
        if isinstance(view_data, dict):
            recorded = view_data.get("width_profile")
        if isinstance(recorded, list) and len(recorded) >= 2:
            profile_samples = len(recorded)
        else:
            profile_samples = 32
    profile_samples = int(profile_samples)
    if profile_samples < 2:
        raise ValueError("profile_samples must be at least 2")
    compare_size = int(payload.get("compare_size", 256))
    if compare_size < 8:
        raise ValueError("compare_size must be at least 8")
    erode_value = int(payload.get("erode", 0))
    if erode_value < 0:
        raise ValueError("erode must be zero or greater")
    bg_tolerance_value = float(payload.get("bg_tolerance", 0.02))
    if not 0.0 <= bg_tolerance_value <= 1.0:
        raise ValueError("bg_tolerance must be between 0 and 1")
    diff_path = rc.safe_output_path(
        payload["_output_dir"], view_name, payload.get("tag"), "diff"
    )
    result = rc.compare_pixels(
        reference["compare_pixels"],
        reference["size"],
        silhouette_pixels,
        silhouette_size,
        reference_mode=reference["reference_mode"],
        render_mode="alpha",
        bg_tolerance=bg_tolerance_value,
        erode=erode_value,
        size=compare_size,
        profile_samples=profile_samples,
        save_diff=True,
        diff_path=diff_path,
    )
    result["reference"] = {
        "path": reference["path"],
        "extraction": result["reference"]["extraction"],
        "stats": result["reference"]["stats"],
    }
    result["render"] = {
        "path": silhouette_path,
        "extraction": result["render"]["extraction"],
        "stats": result["render"]["stats"],
    }
    result["profile_samples"] = profile_samples
    result["view"] = view_name
    return result, diff_path


def _palette_compare(reference, shaded_path, silhouette_path, view_data):
    boxes = reference.get("palette_boxes") or {}
    if not boxes or not shaded_path or not os.path.isfile(shaded_path):
        return None, {}
    shaded_top = _load_rgba_top_safe(shaded_path)
    if shaded_top is None:
        return None, {}
    sil_mask = _silhouette_mask(silhouette_path)
    if sil_mask is not None and sil_mask.shape != shaded_top.shape[:2]:
        sil_mask = None
    deltas = []
    regions = {}
    for name, box in boxes.items():
        ref_entry = rc.sample_box_palette(
            reference["pixels_top"], box, 4, mask=reference["mask"],
            name="palette.%s" % name, restrict_to_mask=True,
        )
        ren_entry = rc.sample_box_palette(
            shaded_top, box, 4, mask=sil_mask, name="palette.%s" % name,
            restrict_to_mask=sil_mask is not None,
        )
        delta = rc.palette_delta(ref_entry["dominant"], ren_entry["dominant"])
        if delta is not None:
            deltas.append(delta)
        regions[name] = {
            "box": box,
            "delta": delta,
            "reference_dominant": ref_entry["dominant"],
            "render_dominant": ren_entry["dominant"],
        }
    return (round(max(deltas), 5) if deltas else None), regions


def _apply_pass(scene, view_layer, pass_name, camera, sun, world_background,
                clay_material, silhouette_material, resolution, samples):
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = resolution
    scene.render.resolution_y = resolution
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    if hasattr(scene.render.image_settings, "media_type"):
        try:
            scene.render.image_settings.media_type = "IMAGE"
        except Exception:
            pass
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.use_border = False
    scene.render.use_compositing = False
    scene.render.use_sequencer = False
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = samples
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"
    scene.view_settings.exposure = 0.0
    scene.view_settings.gamma = 1.0
    if pass_name == "shaded":
        scene.render.film_transparent = False
        if hasattr(view_layer, "material_override"):
            view_layer.material_override = None
        world_background.inputs[0].default_value = (0.08, 0.08, 0.10, 1.0)
        world_background.inputs[1].default_value = 1.0
        _aim_sun(sun, camera, offset_degrees=(0.0, 0.0), energy=3.5, angle_degrees=12.0)
    elif pass_name == "clay":
        scene.render.film_transparent = False
        if hasattr(view_layer, "material_override"):
            view_layer.material_override = clay_material
        world_background.inputs[0].default_value = (0.04, 0.04, 0.04, 1.0)
        world_background.inputs[1].default_value = 1.0
        _aim_sun(sun, camera, offset_degrees=(-18.0, 18.0), energy=3.0, angle_degrees=18.0)
    elif pass_name == "silhouette":
        scene.render.film_transparent = True
        if hasattr(view_layer, "material_override"):
            view_layer.material_override = silhouette_material
        world_background.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
        world_background.inputs[1].default_value = 0.0
        _aim_sun(sun, camera, offset_degrees=(0.0, 0.0), energy=1.0, angle_degrees=12.0)


def _cleanup(created):
    for obj in created.get("objects", []):
        try:
            if obj is not None and obj.name in bpy.data.objects:
                bpy.data.objects.remove(obj, do_unlink=True)
        except Exception:
            pass
    for kind, collection in (
        ("cameras", bpy.data.cameras),
        ("lights", bpy.data.lights),
        ("worlds", bpy.data.worlds),
        ("materials", bpy.data.materials),
    ):
        for block in created.get(kind, []):
            try:
                if block is not None and block.name in collection:
                    collection.remove(block, do_unlink=True)
            except Exception:
                pass


def run(payload=None, spec=None, reference=None, objects=None, views=None,
        focus_box=None, output_dir=None, resolution=None, samples=None,
        passes=None, tag=None, margin=None, profile_samples=None,
        compare_size=None, erode=None, bg_tolerance=None, view=None, **_):
    created = {"objects": [], "cameras": [], "lights": [], "worlds": [], "materials": []}
    saved = None
    try:
        payload = rc.merge_payload(
            payload,
            spec=spec,
            reference=reference,
            objects=objects,
            views=views,
            focus_box=focus_box,
            output_dir=output_dir,
            resolution=resolution,
            samples=samples,
            passes=passes,
            tag=tag,
            margin=margin,
            profile_samples=profile_samples,
            compare_size=compare_size,
            erode=erode,
            bg_tolerance=bg_tolerance,
            view=view,
        )
        if payload.get("views") is not None:
            payload["views"] = rc.json_value(payload["views"], "views") if isinstance(payload["views"], str) and payload["views"].strip().startswith("[") else payload["views"]
        if payload.get("passes") is not None:
            payload["passes"] = rc.json_value(payload["passes"], "passes") if isinstance(payload["passes"], str) and payload["passes"].strip().startswith("[") else payload["passes"]
        if payload.get("objects") is not None:
            payload["objects"] = rc.json_value(payload["objects"], "objects") if isinstance(payload["objects"], str) and payload["objects"].strip().startswith("[") else payload["objects"]
        if payload.get("focus_box") is not None and isinstance(payload["focus_box"], str):
            payload["focus_box"] = rc.json_value(payload["focus_box"], "focus_box")

        resolution_value = int(payload.get("resolution", 1024))
        samples_value = int(payload.get("samples", 16))
        margin_value = float(payload.get("margin", 1.10))
        if resolution_value <= 0:
            raise ValueError("resolution must be a positive integer")
        if samples_value <= 0:
            raise ValueError("samples must be a positive integer")
        if margin_value <= 0:
            raise ValueError("margin must be positive")
        pass_list = _resolve_passes(payload.get("passes"))
        if not payload.get("output_dir"):
            raise ValueError("output_dir is required")
        output_dir_value = rc.ensure_dir(payload.get("output_dir"))
        payload["_output_dir"] = output_dir_value

        scene = bpy.context.scene
        view_layer = bpy.context.view_layer
        selected = _selected_objects(scene, payload.get("objects"))

        spec_data = None
        spec_dir = None
        spec_path = None
        spec_views = {}
        if payload.get("spec"):
            spec_path, spec_data, spec_dir = _load_spec(payload.get("spec"))
            spec_views = spec_data.get("views") or {}

        reference_payload = payload.get("reference")
        if reference_payload and spec_data is not None:
            raise ValueError("pass either spec or reference, not both")

        view_names = payload.get("views")
        simple_reference_view = None
        if reference_payload:
            names = _resolve_names(view_names, "views") if view_names is not None else None
            if names is not None and len(names) != 1:
                raise ValueError("a single reference image needs exactly one view")
            simple_reference_view = names[0] if names else (
                str(payload.get("view") or "front").strip() or "front"
            )
            if simple_reference_view not in VIEW_AXES:
                raise ValueError(
                    "Unknown view %r. Use front, back, left or right." % simple_reference_view
                )
            view_list = [simple_reference_view]
        else:
            if spec_data is None:
                raise ValueError("either 'spec' or 'reference' is required")
            if view_names is None:
                view_list = [name for name in ("front", "back", "left", "right") if name in spec_views]
                if not view_list:
                    raise ValueError(
                        "Spec has no supported view names (front, back, left, right)"
                    )
            else:
                view_list = _resolve_names(view_names, "views")
                for name in view_list:
                    if name not in VIEW_AXES:
                        raise ValueError(
                            "Unknown view %r. Use front, back, left or right." % name
                        )

        if payload.get("focus_box") is not None:
            low, high = _validate_focus_box(payload.get("focus_box"))
            render_bbox = _bbox_dict(np.asarray(low), np.asarray(high))
            dimensions = np.asarray(high) - np.asarray(low)
            center = (np.asarray(low) + np.asarray(high)) * 0.5
        else:
            low, high = _evaluated_bounds(selected)
            render_bbox = _bbox_dict(low, high)
            dimensions = high - low
            center = (low + high) * 0.5
            low = high = None

        saved = _snapshot(scene, view_layer)
        selected_set = set(selected)
        for obj in scene.objects:
            if obj in selected_set:
                obj.hide_render = False
            elif obj.type == "LIGHT" or obj.type in RENDERABLE:
                obj.hide_render = True

        camera_name = _unique_name("CAMERA", "camera")
        camera_obj = _make_camera(scene, camera_name)
        created["objects"].append(camera_obj)
        created["cameras"].append(camera_obj.data)
        sun_name = _unique_name("SUN", "light")
        sun_obj = _make_sun(scene, sun_name)
        created["objects"].append(sun_obj)
        created["lights"].append(sun_obj.data)
        world_name = _unique_name("WORLD", "world")
        temp_world, world_background = _make_world(world_name)
        created["worlds"].append(temp_world)
        clay_name = _make_material_name("CLAY")
        clay_material = _make_clay_material(clay_name)
        created["materials"].append(clay_material)
        silhouette_name = _make_material_name("SIL")
        silhouette_material = _make_emission_material(silhouette_name)
        created["materials"].append(silhouette_material)
        scene.world = temp_world
        scene.camera = camera_obj

        review_warning = (
            "IoU, profiles and palette deltas do not show facial features, trim or material "
            "detail; inspect every full-resolution paired image."
        )
        views_result = {}
        compare_results = {}
        sheet_rows = []
        top_warnings = [review_warning]
        for view_name in view_list:
            axis = VIEW_AXES[view_name]
            horizontal, vertical = _view_extents(dimensions, axis)
            ortho_scale = max(horizontal, vertical) * margin_value
            max_dimension = float(max(dimensions[0], dimensions[1], dimensions[2], 1e-4))
            camera_info = _place_camera(
                camera_obj, Vector(center), axis, ortho_scale, max_dimension
            )
            scene.camera = camera_obj
            paths = {}
            rendered = {}
            for pass_name in pass_list:
                _apply_pass(
                    scene,
                    view_layer,
                    pass_name,
                    camera_obj,
                    sun_obj,
                    world_background,
                    clay_material,
                    silhouette_material,
                    resolution_value,
                    samples_value,
                )
                path = rc.safe_output_path(
                    output_dir_value, view_name, payload.get("tag"), pass_name
                )
                scene.render.filepath = path
                started = time.time()
                status = _render_still()
                if status != {"FINISHED"}:
                    raise RuntimeError(
                        "view %s: %s render did not finish for %s: %s"
                        % (view_name, pass_name, path, sorted(status))
                    )
                _verify_render(path, resolution_value, view_name, pass_name)
                paths[pass_name] = path
                rendered[pass_name] = {"path": path, "seconds": round(time.time() - started, 3)}

            view_warnings = []
            reference_data = None
            view_data = spec_views.get(view_name) if spec_data is not None else None
            if spec_data is not None:
                if isinstance(view_data, dict):
                    reference_data = _prepare_reference(
                        view_data, spec_dir, float(payload.get("bg_tolerance", 0.02))
                    )
                else:
                    view_warnings.append(
                        "No reference recorded for view %r; renders are not compared" % view_name
                    )
            elif reference_payload and view_name == simple_reference_view:
                reference_data = _prepare_simple_reference(
                    reference_payload, float(payload.get("bg_tolerance", 0.02))
                )

            reference_panel = None
            if reference_data is not None:
                ref_crop_path = rc.safe_output_path(
                    output_dir_value, view_name, payload.get("tag"), "reference_crop"
                )
                reference_panel = _reference_crop_panel(reference_data, ref_crop_path)
                paths["reference_crop"] = ref_crop_path
                view_warnings.extend(reference_data.get("warnings") or [])

            metrics = {}
            if reference_data is not None and "silhouette" not in paths:
                view_warnings.append(
                    "silhouette pass was not rendered, so reference metrics were not computed"
                )
            if reference_data is not None and "silhouette" in paths:
                comparison, diff_path = _compare_with_reference(
                    reference_data, paths["silhouette"], payload, view_data, view_name
                )
                compare_json = rc.safe_output_path(
                    output_dir_value, view_name, payload.get("tag"), "compare", extension=".json"
                )
                palette_delta, palette_regions = _palette_compare(
                    reference_data, paths.get("shaded"), paths["silhouette"], view_data or {}
                )
                metrics = {
                    "iou": comparison["iou"],
                    "aspect_delta": comparison["aspect_delta"],
                    "aspect_ratios": comparison["aspect_ratios"],
                    "profile_max_error": comparison["profile_max_error"],
                    "profile_samples": comparison["profile_samples"],
                    "reference_resolution": comparison["reference"]["stats"]["size"],
                    "render_resolution": comparison["render"]["stats"]["size"],
                }
                if palette_delta is not None:
                    metrics["palette_delta"] = palette_delta
                    comparison["palette_delta"] = palette_delta
                    comparison["palette_regions"] = palette_regions
                comparison["metrics"] = metrics
                comparison["paths"] = {
                    **paths,
                    "diff": diff_path,
                    "compare_json": compare_json,
                }
                comparison["generated_at"] = time.time()
                comparison["warnings"] = list(comparison.get("warnings") or []) + [review_warning]
                view_warnings.extend(comparison.get("warnings") or [])
                rc.atomic_write_json(compare_json, comparison)
                paths["compare_json"] = compare_json
                paths["diff"] = diff_path
                compare_results[view_name] = comparison

            if not view_warnings:
                view_warnings.append(review_warning)
            elif review_warning not in view_warnings:
                view_warnings.append(review_warning)

            render_mask = (
                _silhouette_mask(paths.get("silhouette")) if "silhouette" in paths else None
            )
            render_bbox_pixels = rc.mask_bbox(render_mask) if render_mask is not None else None

            def _render_panel(pass_key, crop_bbox):
                if pass_key not in paths:
                    return None
                image = _load_rgba_top_safe(paths[pass_key])
                if image is None:
                    return None
                return _crop_rgba(image, crop_bbox)

            shaded_panel = _render_panel("shaded", render_bbox_pixels)
            clay_panel = _render_panel("clay", render_bbox_pixels)
            silhouette_panel = _render_panel("silhouette", render_bbox_pixels)
            diff_panel = _load_rgba_top_safe(paths.get("diff")) if "diff" in paths else None
            sheet_rows.append(
                [reference_panel, shaded_panel, clay_panel, silhouette_panel, diff_panel]
            )

            views_result[view_name] = {
                "paths": paths,
                "metrics": metrics,
                "warnings": view_warnings,
                "render_bbox": render_bbox,
                "camera": camera_info,
                "rendered": rendered,
            }

        if sheet_rows:
            contact_path = rc.safe_output_path(
                output_dir_value, "contact_sheet", payload.get("tag")
            )
            sheet = rc.assemble_contact_sheet(sheet_rows, panel_size=320, columns=5, pad=4)
            rc.save_rgba_top(contact_path, sheet)
        else:
            contact_path = None

        return {
            "ok": True,
            "views": views_result,
            "contact_sheet": contact_path,
            "compare_results": compare_results,
            "output_dir": output_dir_value,
            "resolution": resolution_value,
            "samples": samples_value,
            "passes": pass_list,
            "objects": [obj.name for obj in selected],
            "warnings": top_warnings,
            "spec": spec_path,
            "reference": rc.resolve_path(str(reference_payload)) if reference_payload else None,
        }
    except Exception as exc:
        return rc.error_result(exc)
    finally:
        if saved is not None:
            try:
                _restore(bpy.context.scene, bpy.context.view_layer, saved)
            except Exception:
                pass
        _cleanup(created)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--spec", default=None, help="reference spec JSON path")
    parser.add_argument("--reference", default=None, help="single reference image for a simple compare")
    parser.add_argument("--objects", nargs="+", default=None, help="exact assembled object names")
    parser.add_argument("--views", nargs="+", default=None,
                        choices=["front", "back", "left", "right"], help="orthographic views")
    parser.add_argument("--focus-box", dest="focus_box", default=None,
                        help="JSON world-space box {min:[x,y,z],max:[x,y,z]}")
    parser.add_argument("--output-dir", dest="output_dir", default=None,
                        help="directory for all renders, diffs and comparison JSON")
    parser.add_argument("--resolution", type=int, default=None, help="square PNG resolution")
    parser.add_argument("--samples", type=int, default=None, help="EEVEE render samples")
    parser.add_argument("--passes", nargs="+", default=None,
                        choices=["shaded", "clay", "silhouette"], help="render passes")
    parser.add_argument("--tag", default=None, help="filename suffix for this comparison")
    parser.add_argument("--margin", type=float, default=None, help="orthographic framing margin")
    parser.add_argument("--profile-samples", dest="profile_samples", type=int, default=None,
                        help="height width-profile sample count")
    parser.add_argument("--compare-size", dest="compare_size", type=int, default=None,
                        help="normalized comparison size")
    parser.add_argument("--erode", type=int, default=None, help="erode masks by N pixels")
    parser.add_argument("--bg-tolerance", dest="bg_tolerance", type=float, default=None,
                        help="background flood segmentation tolerance")
    parser.add_argument("--view", default=None, help="view name for a simple reference compare")
    bx.cli(run, parser)
