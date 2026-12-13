"""Create or refresh the fixed orthographic reference camera rig.

Payload::

    {
      "object": "Human",
      "detail": ["face", "hands", "torso"],
      "margin": 1.12,
      "resolution": 1024,
      "create_light": true
    }

The rig lives in the ``REF_CAMERAS`` collection:

  MPFB_CAM_PIVOT  empty at the human origin
  CAM_FRONT       (0, -1, 0) looking at the human
  CAM_BACK        (0, +1, 0)
  CAM_LEFT        (-1, 0, 0)
  CAM_RIGHT       (+1, 0, 0)
  CAM_FACE        orthographic detail view of the head
  CAM_HANDS       orthographic overview of both hands
  CAM_HAND_L      character left hand (+X)
  CAM_HAND_R      character right hand (-X)
  CAM_TORSO       orthographic detail view of the torso

Every camera is orthographic and square-framed. Re-running the script refreshes
all positions and ortho scales from the current evaluated human bounding box.
The script intentionally sets the scene render resolution to a square
``resolution x resolution`` and makes ``CAM_FRONT`` the active scene camera; call
``render_views`` to render and restore the previous scene settings.

Every collection, object, camera data-block and light this script creates is
tagged with the ``mpfb_character`` ownership marker. A pre-existing fixed name
that this skill does not own is left untouched and reported as an error.

Usage:
  run_in_blender.py --tool setup_cameras -- --object Human --detail face hands --resolution 1024
  Blender Lab MCP: import setup_cameras; result = setup_cameras.run({"object": "Human"})
"""

import math
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

TOOL = "mpfb_character"
COLLECTION_NAME = "REF_CAMERAS"
PIVOT_NAME = "MPFB_CAM_PIVOT"
LIGHT_NAME = "MPFB_KEY_LIGHT"

BODY_VIEWS = {
    "CAM_FRONT": Vector((0.0, -1.0, 0.0)),
    "CAM_BACK": Vector((0.0, 1.0, 0.0)),
    "CAM_LEFT": Vector((-1.0, 0.0, 0.0)),
    "CAM_RIGHT": Vector((1.0, 0.0, 0.0)),
}

DETAIL_VIEWS = {
    "face": [("CAM_FACE", "face")],
    "torso": [("CAM_TORSO", "torso")],
    "hands": [
        ("CAM_HANDS", "hands"),
        ("CAM_HAND_L", "hand_l"),
        ("CAM_HAND_R", "hand_r"),
    ],
    "hand_l": [("CAM_HAND_L", "hand_l")],
    "hand_r": [("CAM_HAND_R", "hand_r")],
}


def _collection():
    collection = bpy.data.collections.get(COLLECTION_NAME)
    if collection is not None and not bx.owns(collection, TOOL):
        raise ValueError(
            "%s exists but was not created by this skill; rename or remove it first"
            % COLLECTION_NAME
        )
    if collection is None:
        collection = bpy.data.collections.new(COLLECTION_NAME)
    if bpy.context.scene.collection.children.get(collection.name) is None:
        bpy.context.scene.collection.children.link(collection)
    bx.tag(collection, TOOL)
    return collection


def _pivot(human, collection):
    pivot = bpy.data.objects.get(PIVOT_NAME)
    if pivot is not None:
        if not bx.owns(pivot, TOOL):
            raise ValueError(
                "%s exists but was not created by this skill; rename or remove it first"
                % PIVOT_NAME
            )
        if pivot.type != "EMPTY":
            raise ValueError("%s exists but is not an EMPTY" % PIVOT_NAME)
    else:
        pivot = bpy.data.objects.new(PIVOT_NAME, None)
        collection.objects.link(pivot)
    for parent_collection in list(pivot.users_collection):
        if parent_collection != collection:
            parent_collection.objects.unlink(pivot)
    if collection.objects.get(pivot.name) is None:
        collection.objects.link(pivot)
    pivot.parent = None
    pivot.location = human.matrix_world.translation.copy()
    pivot.rotation_euler = (0.0, 0.0, 0.0)
    pivot.scale = (1.0, 1.0, 1.0)
    pivot.empty_display_type = "PLAIN_AXES"
    pivot.empty_display_size = 0.2
    bx.tag(pivot, TOOL)
    return pivot


def _group_indices(mesh_service, human, group_name):
    return [pair[0] for pair in mesh_service.find_vertices_in_vertex_group(human, group_name)]


def _mean_z(coords, indices):
    if not indices:
        return None
    return sum(coords[index].z for index in indices) / float(len(indices))


def _mean_x(coords, indices):
    if not indices:
        return None
    return sum(coords[index].x for index in indices) / float(len(indices))


def _region_points(human, services, region):
    mesh_service = services["MeshService"]
    coords = mc.evaluated_vertex_coordinates(human)
    body = _group_indices(mesh_service, human, "body") or list(range(len(coords)))
    body_set = set(body)
    bbox = mc.evaluated_bbox(human)
    height = bbox["dimensions"].z
    center_x = bbox["center"].x

    if region == "torso" or region == "face":
        neck_indices = _group_indices(mesh_service, human, "joint-neck")
        pelvis_indices = _group_indices(mesh_service, human, "joint-pelvis")
        neck_z = _mean_z(coords, neck_indices)
        pelvis_z = _mean_z(coords, pelvis_indices)
        if neck_z is None or pelvis_z is None:
            raise ValueError("Missing joint-neck/joint-pelvis vertex groups")
        if region == "face":
            ears = set(_group_indices(mesh_service, human, "ears"))
            jaw_indices = _group_indices(mesh_service, human, "joint-jaw")
            jaw_z = _mean_z(coords, jaw_indices)
            face_floor = (jaw_z if jaw_z is not None else neck_z) - height * 0.015
            selected = [
                index
                for index in (body_set | ears)
                if coords[index].z >= face_floor
            ]
            if not selected:
                selected = [index for index in body if coords[index].z >= bbox["max"].z - height * 0.2]
            return selected
        shoulder_l = _mean_x(coords, _group_indices(mesh_service, human, "joint-l-shoulder"))
        shoulder_r = _mean_x(coords, _group_indices(mesh_service, human, "joint-r-shoulder"))
        shoulder_x = max(
            abs(value - center_x)
            for value in (shoulder_l, shoulder_r)
            if value is not None
        ) if (shoulder_l is not None or shoulder_r is not None) else height * 0.12
        x_limit = max(shoulder_x * 1.45, height * 0.10)
        selected = [
            index
            for index in body
            if pelvis_z <= coords[index].z <= neck_z
            and abs(coords[index].x - center_x) <= x_limit
        ]
        if not selected:
            selected = [index for index in body if pelvis_z <= coords[index].z <= neck_z]
        return selected

    if region in {"hands", "hand_l", "hand_r"}:
        nails = _group_indices(mesh_service, human, "fingernails")
        if region == "hand_l":
            nails = [index for index in nails if coords[index].x >= center_x]
            side = 1
        elif region == "hand_r":
            nails = [index for index in nails if coords[index].x < center_x]
            side = -1
        else:
            side = 0
        if not nails:
            return [
                index
                for index in body
                if abs(coords[index].x - center_x) > bbox["dimensions"].x * 0.35
                and abs(coords[index].z - bbox["center"].z) < height * 0.15
                and (side == 0 or (coords[index].x - center_x) * side >= 0)
            ]
        nail_zs = [coords[index].z for index in nails]
        low, high = min(nail_zs), max(nail_zs)
        selected = list(nails)
        selected.extend(
            index
            for index in body
            if low - height * 0.05 <= coords[index].z <= high + height * 0.05
            and abs(coords[index].x - center_x) > bbox["dimensions"].x * 0.25
            and (side == 0 or (coords[index].x - center_x) * side >= 0)
        )
        return selected

    raise ValueError("Unknown detail region %r" % region)


def _points_bbox(coords, indices):
    points = [coords[index] for index in indices]
    if not points:
        raise ValueError("Region has no vertices")
    minimum = Vector(
        (
            min(point.x for point in points),
            min(point.y for point in points),
            min(point.z for point in points),
        )
    )
    maximum = Vector(
        (
            max(point.x for point in points),
            max(point.y for point in points),
            max(point.z for point in points),
        )
    )
    return {
        "min": minimum,
        "max": maximum,
        "center": (minimum + maximum) * 0.5,
        "dimensions": maximum - minimum,
    }


def _camera_object(name, collection):
    camera = bpy.data.objects.get(name)
    if camera is not None and not bx.owns(camera, TOOL):
        raise ValueError(
            "%s exists but was not created by this skill; rename or remove it first" % name
        )
    if camera is None:
        data = bpy.data.cameras.new(name)
        camera = bpy.data.objects.new(name, data)
        collection.objects.link(camera)
    elif camera.type != "CAMERA":
        raise ValueError("%s exists but is not a camera" % name)
    else:
        if collection.objects.get(camera.name) is None:
            collection.objects.link(camera)
        if camera.data is None:
            camera.data = bpy.data.cameras.new(name)
        elif not bx.owns(camera.data, TOOL):
            raise ValueError(
                "%s camera data was not created by this skill; rename or remove it first"
                % name
            )
    camera.name = name
    camera.data.name = name
    bx.tag(camera, TOOL)
    bx.tag(camera.data, TOOL)
    return camera


def _place_camera(camera, pivot, axis, center, horizontal, vertical, margin, distance_hint):
    distance = max(distance_hint, 2.0)
    world_location = center + axis * distance
    camera.parent = pivot
    camera.matrix_parent_inverse.identity()
    camera.location = world_location - pivot.matrix_world.translation
    direction = (center - world_location).normalized()
    camera.rotation_mode = "XYZ"
    camera.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = max(horizontal, vertical) * margin
    camera.data.clip_start = 0.01
    camera.data.clip_end = max(distance * 4.0, 10.0)
    return {
        "name": camera.name,
        "axis": [axis.x, axis.y, axis.z],
        "world_location": [round(v, 4) for v in world_location],
        "ortho_scale": round(camera.data.ortho_scale, 4),
        "aim": [round(v, 4) for v in center],
    }


def _view_extents(dimensions, axis):
    if abs(axis.x) > 0.5:
        return dimensions.y, dimensions.z
    return dimensions.x, dimensions.z


def run(payload=None, object=None, detail=None, margin=None, detail_margin=None,
        resolution=None, create_light=None, **_):
    try:
        payload = mc.merge_payload(
            payload,
            object=object,
            detail=detail,
            margin=margin,
            detail_margin=detail_margin,
            resolution=resolution,
            create_light=create_light,
        )
        margin = float(payload.get("margin", 1.12))
        detail_margin = float(payload.get("detail_margin", 1.35))
        resolution = int(payload.get("resolution", 1024))
        if resolution <= 0:
            raise ValueError("resolution must be a positive integer")
        if margin <= 0 or detail_margin <= 0:
            raise ValueError("margin and detail_margin must be positive")
        services = mc.get_services()
        human = mc.get_human(payload)
        collection = _collection()
        pivot = _pivot(human, collection)
        bpy.context.view_layer.update()

        bpy.context.scene.render.resolution_x = resolution
        bpy.context.scene.render.resolution_y = resolution
        bpy.context.scene.render.resolution_percentage = 100

        body_bbox = mc.evaluated_bbox(human)
        cameras = {}
        for name, axis in BODY_VIEWS.items():
            camera = _camera_object(name, collection)
            horizontal, vertical = _view_extents(body_bbox["dimensions"], axis)
            cameras[name] = _place_camera(
                camera,
                pivot,
                axis,
                body_bbox["center"],
                horizontal,
                vertical,
                margin,
                max(body_bbox["dimensions"]) * 2.0 + 2.0,
            )

        detail = payload.get("detail")
        if detail is None:
            detail = list(DETAIL_VIEWS.keys())
        coords = mc.evaluated_vertex_coordinates(human)
        detail_bboxes = {}
        for region in detail:
            region = str(region).lower()
            if region not in DETAIL_VIEWS:
                raise ValueError(
                    "Unknown detail region %r. Use face, hands, torso, hand_l or hand_r."
                    % region
                )
            for camera_name, region_key in DETAIL_VIEWS[region]:
                indices = _region_points(human, services, region_key)
                region_bbox = _points_bbox(coords, indices)
                detail_bboxes[region_key] = {
                    "min": [round(v, 4) for v in region_bbox["min"]],
                    "max": [round(v, 4) for v in region_bbox["max"]],
                    "dimensions": [round(v, 4) for v in region_bbox["dimensions"]],
                }
                camera = _camera_object(camera_name, collection)
                axis = Vector((0.0, -1.0, 0.0))
                horizontal = region_bbox["dimensions"].x
                vertical = region_bbox["dimensions"].z
                cameras[camera.name] = _place_camera(
                    camera,
                    pivot,
                    axis,
                    region_bbox["center"],
                    horizontal,
                    vertical,
                    detail_margin,
                    max(max(region_bbox["dimensions"]), max(body_bbox["dimensions"])) * 2.0
                    + 2.0,
                )

        if payload.get("create_light", True):
            light = bpy.data.objects.get(LIGHT_NAME)
            if light is not None:
                if (
                    not bx.owns(light, TOOL)
                    or light.type != "LIGHT"
                    or light.data is None
                    or not bx.owns(light.data, TOOL)
                ):
                    raise ValueError(
                        "%s exists but was not created by this skill; rename or remove it first"
                        % LIGHT_NAME
                    )
            else:
                light_data = bpy.data.lights.new(LIGHT_NAME, "SUN")
                light_data.energy = 3.5
                light_data.angle = math.radians(12.0)
                light = bpy.data.objects.new(LIGHT_NAME, light_data)
                collection.objects.link(light)
                bx.tag(light, TOOL)
                bx.tag(light_data, TOOL)

        front = bpy.data.objects.get("CAM_FRONT")
        if front is not None:
            bpy.context.scene.camera = front

        bpy.context.view_layer.update()
        return {
            "ok": True,
            "object": human.name,
            "collection": collection.name,
            "pivot": pivot.name,
            "resolution": resolution,
            "body_bbox": {
                "min": [round(v, 4) for v in body_bbox["min"]],
                "max": [round(v, 4) for v in body_bbox["max"]],
                "dimensions": [round(v, 4) for v in body_bbox["dimensions"]],
            },
            "detail_bboxes": detail_bboxes,
            "cameras": cameras,
            "next": "Run render_views with cameras=['CAM_FRONT'] etc.",
        }
    except Exception as exc:
        return mc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--object", default=None, help="MPFB human object name")
    parser.add_argument("--detail", nargs="+", default=None, choices=["face", "hands", "torso", "hand_l", "hand_r"],
                        help="detail regions to frame")
    parser.add_argument("--margin", type=float, default=None, help="body framing margin")
    parser.add_argument("--detail-margin", type=float, default=None, help="detail framing margin")
    parser.add_argument("--resolution", type=int, default=None, help="square render resolution")
    parser.add_argument("--no-light", dest="create_light", action="store_false", default=None,
                        help="do not create the key light")
    parser.add_argument("--save", default=None, help="save .blend after a successful run")
    bx.cli(run, parser)
