"""Render shaded and silhouette passes from the REF_CAMERAS rig.

Payload::

    {
      "object": "Human",
      "cameras": ["CAM_FRONT", "CAM_LEFT"],
      "output_dir": "/tmp/mpfb_verify",
      "resolution": 1024,
      "samples": 16,
      "shaded": true,
      "silhouette": true,
      "tag": "v1"
    }

Silhouette passes are EEVEE renders with a transparent film and a flat white
emission material override. The alpha channel is the binary mask; compare_silhouette
uses it directly. Other mesh objects are hidden during rendering and restored
afterwards.

The scene camera, resolution, world, render settings and key light are restored
after every call. Output filenames are sanitized from the camera name and ``tag``
and must resolve inside ``output_dir``. The key light must have been created by
this skill; an unowned ``MPFB_KEY_LIGHT`` is reported as an error.

Usage:
  run_in_blender.py --tool render_views -- --object Human --cameras CAM_FRONT CAM_LEFT --output-dir /tmp/verify
  Blender Lab MCP: import render_views; result = render_views.run({"output_dir": "/tmp/verify"})
"""

import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402
import numpy as np  # noqa: E402
import setup_cameras  # noqa: E402

TOOL = "mpfb_character"
COLLECTION_NAME = "REF_CAMERAS"
LIGHT_NAME = "MPFB_KEY_LIGHT"


def _silhouette_material():
    """Create a fresh, tagged override material; the caller removes it."""
    material = bpy.data.materials.new("MPFB_SIL_OVERRIDE")
    material.use_nodes = True
    nodes = material.node_tree.nodes
    nodes.clear()
    output = nodes.new("ShaderNodeOutputMaterial")
    emission = nodes.new("ShaderNodeEmission")
    emission.inputs["Color"].default_value = (1.0, 1.0, 1.0, 1.0)
    emission.inputs["Strength"].default_value = 1.0
    material.node_tree.links.new(emission.outputs[0], output.inputs[0])
    material.diffuse_color = (1.0, 1.0, 1.0, 1.0)
    bx.tag(material, TOOL)
    return material


def _image_alpha_stats(path):
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        buffer = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(buffer)
        pixels = buffer.reshape(height, width, 4)
        alpha = pixels[:, :, 3]
        mask = alpha > 0.5
        if not mask.any():
            return {"alpha_fraction": 0.0, "bbox": None, "size": [width, height]}
        ys, xs = np.nonzero(mask)
        return {
            "alpha_fraction": round(float(mask.mean()), 5),
            "bbox": [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
            "size": [width, height],
        }
    finally:
        bpy.data.images.remove(image)


def _render_still():
    """Render the current camera to ``scene.render.filepath``; isolated for tests."""
    return bpy.ops.render.render(write_still=True)


def _verify_render(path, resolution, camera_name):
    """Require a non-empty PNG of the requested square size."""
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        raise RuntimeError(
            "camera %s: render output is missing or empty: %s" % (camera_name, path)
        )
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width != resolution or height != resolution:
            raise RuntimeError(
                "camera %s: render output %s is %dx%d, expected %dx%d"
                % (camera_name, path, width, height, resolution, resolution)
            )
    finally:
        bpy.data.images.remove(image)


def _temporary_world():
    """Create a tagged verification world; the caller restores and removes it."""
    world = bpy.data.worlds.new("MPFB_VERIFY_WORLD")
    world.use_nodes = True
    background = world.node_tree.nodes.get("Background")
    if background is None:
        background = world.node_tree.nodes.new("ShaderNodeBackground")
        output = world.node_tree.nodes.get("World Output")
        if output is None:
            output = world.node_tree.nodes.new("ShaderNodeOutputWorld")
        world.node_tree.links.new(background.outputs[0], output.inputs[0])
    background.inputs[0].default_value = (0.08, 0.08, 0.10, 1.0)
    background.inputs[1].default_value = 1.0
    bx.tag(world, TOOL)
    return world


def run(payload=None, object=None, cameras=None, output_dir=None, resolution=None,
        samples=None, shaded=None, silhouette=None, tag=None, auto_frame=None,
        margin=None, detail=None, **_):
    saved = {}
    hidden = []
    override_material = None
    temp_world = None
    try:
        payload = mc.merge_payload(
            payload,
            object=object,
            cameras=cameras,
            output_dir=output_dir,
            resolution=resolution,
            samples=samples,
            shaded=shaded,
            silhouette=silhouette,
            tag=tag,
            auto_frame=auto_frame,
            margin=margin,
            detail=detail,
        )
        resolution = int(payload.get("resolution", 1024))
        samples = int(payload.get("samples", 16))
        if resolution <= 0:
            raise ValueError("resolution must be a positive integer")
        if samples <= 0:
            raise ValueError("samples must be a positive integer")
        if float(payload.get("margin", 1.12)) <= 0:
            raise ValueError("margin must be positive")
        do_shaded = bool(payload.get("shaded", True))
        do_silhouette = bool(payload.get("silhouette", True))
        if not do_shaded and not do_silhouette:
            raise ValueError("Enable shaded and/or silhouette")

        human = mc.get_human(payload)
        scene = bpy.context.scene
        view_layer = bpy.context.view_layer

        saved["engine"] = scene.render.engine
        saved["resolution_x"] = scene.render.resolution_x
        saved["resolution_y"] = scene.render.resolution_y
        saved["resolution_percentage"] = scene.render.resolution_percentage
        saved["film_transparent"] = scene.render.film_transparent
        saved["filepath"] = scene.render.filepath
        saved["image_format"] = scene.render.image_settings.file_format
        saved["color_mode"] = scene.render.image_settings.color_mode
        saved["camera"] = scene.camera
        saved["world"] = scene.world
        saved["view_transform"] = scene.view_settings.view_transform
        saved["look"] = scene.view_settings.look
        saved["exposure"] = scene.view_settings.exposure
        saved["gamma"] = scene.view_settings.gamma
        saved["eevee_samples"] = getattr(scene.eevee, "taa_render_samples", None)
        saved["material_override"] = getattr(view_layer, "material_override", None)

        cameras_payload = payload.get("cameras", ["CAM_FRONT"])
        if isinstance(cameras_payload, str):
            cameras_payload = [cameras_payload]

        framing = None
        if payload.get("auto_frame", True):
            framing_payload = {
                "object": human.name,
                "resolution": resolution,
                "margin": payload.get("margin", 1.12),
            }
            if "detail" in payload:
                framing_payload["detail"] = payload["detail"]
            framing = setup_cameras.run(framing_payload)
            if not framing.get("ok"):
                raise ValueError(
                    "Camera refresh failed: %s" % framing.get("error", framing)
                )
            bpy.context.view_layer.update()

        collection = bpy.data.collections.get(COLLECTION_NAME)
        if collection is None:
            raise ValueError("REF_CAMERAS collection missing; run setup_cameras first")
        if not bx.owns(collection, TOOL):
            raise ValueError(
                "%s exists but was not created by this skill; rename or remove it first"
                % COLLECTION_NAME
            )
        available = [obj for obj in collection.objects if obj.type == "CAMERA"]
        if not available:
            raise ValueError("No cameras in REF_CAMERAS; run setup_cameras first")
        if cameras_payload == ["all"] or cameras_payload == "all":
            cameras = sorted(available, key=lambda obj: obj.name)
        else:
            cameras = []
            for name in cameras_payload:
                camera = bpy.data.objects.get(name)
                if camera is None or camera.type != "CAMERA":
                    raise ValueError("Camera %r not found" % name)
                cameras.append(camera)
        for camera in cameras:
            if not bx.owns(camera, TOOL):
                raise ValueError(
                    "Camera %r was not created by this skill; rename or remove it first"
                    % camera.name
                )

        output_dir = mc.ensure_dir(payload.get("output_dir"))
        tag = payload.get("tag")

        temp_world = _temporary_world()
        scene.world = temp_world

        scene.render.engine = "BLENDER_EEVEE"
        scene.render.resolution_x = resolution
        scene.render.resolution_y = resolution
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.image_settings.color_mode = "RGBA"
        if hasattr(scene.eevee, "taa_render_samples"):
            scene.eevee.taa_render_samples = samples
        scene.view_settings.view_transform = "Standard"
        scene.view_settings.look = "None"
        scene.view_settings.exposure = 0.0
        scene.view_settings.gamma = 1.0

        keep = {human}
        try:
            keep.update(human.children_recursive)
        except Exception:
            pass
        if payload.get("hide_others", True):
            for obj in scene.objects:
                if obj in keep or obj.type not in {"MESH", "CURVE", "SURFACE", "META", "FONT"}:
                    continue
                hidden.append((obj, obj.hide_render))
                obj.hide_render = True

        key_light = bpy.data.objects.get(LIGHT_NAME)
        if key_light is not None and (
            not bx.owns(key_light, TOOL)
            or key_light.type != "LIGHT"
            or key_light.data is None
            or not bx.owns(key_light.data, TOOL)
        ):
            raise ValueError(
                "%s exists but was not created by this skill; rename or remove it first"
                % LIGHT_NAME
            )
        saved["key_rotation"] = tuple(key_light.rotation_euler) if key_light else None
        saved["key_energy"] = key_light.data.energy if key_light else None
        if key_light is not None:
            key_light.data.energy = float(payload.get("light_energy", 3.5))

        if do_silhouette and hasattr(view_layer, "material_override"):
            override_material = _silhouette_material()

        renders = {}
        for camera in cameras:
            scene.camera = camera
            if key_light is not None:
                key_light.rotation_euler = camera.matrix_world.to_euler()
            entry = {"camera": camera.name}

            if do_shaded:
                scene.render.film_transparent = False
                if hasattr(view_layer, "material_override"):
                    view_layer.material_override = None
                path = mc.safe_output_path(output_dir, camera.name, tag, "shaded")
                scene.render.filepath = path
                started = time.time()
                status = _render_still()
                if status != {"FINISHED"}:
                    raise RuntimeError(
                        "camera %s: shaded render did not finish for %s: %s"
                        % (camera.name, path, sorted(status))
                    )
                _verify_render(path, resolution, camera.name)
                entry["shaded"] = path
                entry["shaded_seconds"] = round(time.time() - started, 3)

            if do_silhouette:
                scene.render.film_transparent = True
                if override_material is not None:
                    view_layer.material_override = override_material
                path = mc.safe_output_path(output_dir, camera.name, tag, "silhouette")
                scene.render.filepath = path
                started = time.time()
                status = _render_still()
                if status != {"FINISHED"}:
                    raise RuntimeError(
                        "camera %s: silhouette render did not finish for %s: %s"
                        % (camera.name, path, sorted(status))
                    )
                _verify_render(path, resolution, camera.name)
                entry["silhouette"] = path
                entry["silhouette_seconds"] = round(time.time() - started, 3)
                entry["silhouette_stats"] = _image_alpha_stats(path)

            renders[camera.name] = entry

        return {
            "ok": True,
            "object": human.name,
            "output_dir": output_dir,
            "resolution": resolution,
            "samples": samples,
            "camera_refresh": bool(framing),
            "camera_framing": framing,
            "renders": renders,
        }
    except Exception as exc:
        return mc.error_result(exc)
    finally:
        for obj, state in hidden:
            try:
                obj.hide_render = state
            except Exception:
                pass
        try:
            if "material_override" in saved and hasattr(bpy.context.view_layer, "material_override"):
                bpy.context.view_layer.material_override = saved["material_override"]
        except Exception:
            pass
        if override_material is not None:
            try:
                bpy.data.materials.remove(override_material, do_unlink=True)
            except Exception:
                pass
        try:
            scene = bpy.context.scene
            if "engine" in saved:
                scene.render.engine = saved["engine"]
            for key in ("resolution_x", "resolution_y", "resolution_percentage", "film_transparent", "filepath"):
                if key in saved:
                    setattr(scene.render, key, saved[key])
            if "image_format" in saved:
                scene.render.image_settings.file_format = saved["image_format"]
            if "color_mode" in saved:
                scene.render.image_settings.color_mode = saved["color_mode"]
            if "camera" in saved:
                scene.camera = saved["camera"]
            if "world" in saved:
                scene.world = saved["world"]
            for key, attr in (
                ("view_transform", "view_transform"),
                ("look", "look"),
                ("exposure", "exposure"),
                ("gamma", "gamma"),
            ):
                if key in saved:
                    setattr(scene.view_settings, attr, saved[key])
            if saved.get("eevee_samples") is not None and hasattr(scene.eevee, "taa_render_samples"):
                scene.eevee.taa_render_samples = saved["eevee_samples"]
            key_light = bpy.data.objects.get(LIGHT_NAME)
            if key_light is not None and saved.get("key_rotation") is not None:
                key_light.rotation_euler = saved["key_rotation"]
                key_light.data.energy = saved["key_energy"]
        except Exception:
            pass
        if temp_world is not None:
            try:
                bpy.data.worlds.remove(temp_world, do_unlink=True)
            except Exception:
                pass


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--object", default=None, help="MPFB human object name")
    parser.add_argument("--cameras", nargs="+", default=None, help="camera names or 'all'")
    parser.add_argument("--output-dir", default=None, help="directory for rendered images")
    parser.add_argument("--resolution", type=int, default=None, help="square render resolution")
    parser.add_argument("--samples", type=int, default=None, help="EEVEE samples")
    parser.add_argument("--no-shaded", dest="shaded", action="store_false", default=None,
                        help="skip shaded passes")
    parser.add_argument("--no-silhouette", dest="silhouette", action="store_false", default=None,
                        help="skip silhouette passes")
    parser.add_argument("--tag", default=None, help="filename suffix for this verification pass")
    parser.add_argument("--no-auto-frame", dest="auto_frame", action="store_false", default=None,
                        help="keep the current camera framing")
    parser.add_argument("--margin", type=float, default=None, help="body framing margin")
    parser.add_argument("--detail", nargs="+", default=None, choices=["face", "hands", "torso", "hand_l", "hand_r"],
                        help="detail regions to reframe")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
