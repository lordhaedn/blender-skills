"""Measure an MPFB human body and world-space region boxes without rendering.

Payload::

    {
      "object": "Human",
      "regions": ["face", "torso", "hands", "hand_l", "hand_r"]
    }

Coordinates come from the evaluated MPFB base mesh with helper MASK and SUBSURF
modifiers temporarily disabled, so shape keys/macros are measured and vertex
group indices still match the base mesh. The tool creates no cameras, lights or
renders.

Measurements (world scene units; metric unit scale 1.0 gives meters):
  body_height      bounding-box height of the body vertex group
  head_height      crown (top of body bbox) to the mean joint-jaw anchor z
  shoulder_width   horizontal X distance between joint-l-shoulder and
                   joint-r-shoulder anchor means
  hip_width        X span of body vertices within +/-1.5% of body height around
                   the joint-pelvis anchor z, limited to a central band near
                   shoulder width so arms/hands do not join the cross-section
  leg_length       joint-pelvis anchor z to the bottom of the body bbox
  ratios           each measurement divided by body_height

Region boxes select base-mesh vertices from the MPFB vertex groups:
  face     body + ears from just below joint-jaw (or joint-neck) to the crown
  torso    body between joint-pelvis and joint-neck, limited near shoulder width
  hands    both hands around the fingernails band
  hand_l   character left hand (+X)
  hand_r   character right hand (-X)

Missing optional vertex groups produce explicit warnings and null measurements;
face/torso requests fail explicitly when joint-neck/joint-pelvis are missing.
Pass a returned region box directly as ``focus_box`` to ``render_compare`` and
compare measured ratios with ``reference_probe`` part measurements.

Usage:
  run_in_blender.py --blend human.blend --tool measure_human -- --object Human --regions face torso hands
  Blender Lab MCP: import measure_human; result = measure_human.run({"object": "Human", "regions": ["face"]})
"""

import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _mpfb_common as mc  # noqa: E402
import bpy  # noqa: E402
from mathutils import Vector  # noqa: E402

STANDARD_REGIONS = ["face", "torso", "hands", "hand_l", "hand_r"]
HIP_BAND_FRACTION = 0.015
DEFINITIONS = {
    "head_height": "body bbox crown z minus mean joint-jaw anchor z",
    "head_height_ratio": "head_height / body_height",
    "shoulder_width": "abs(mean joint-l-shoulder x - mean joint-r-shoulder x)",
    "shoulder_width_ratio": "shoulder_width / body_height",
    "hip_width": (
        "world X span of body vertices within +/-1.5% of body_height around the "
        "mean joint-pelvis anchor z, limited to a central band near shoulder width "
        "to exclude hands and arms"
    ),
    "hip_width_ratio": "hip_width / body_height",
    "leg_length": "mean joint-pelvis anchor z minus body bbox minimum z",
    "leg_length_ratio": "leg_length / body_height",
}


def _round_vec(vector, digits=5):
    return [round(float(value), digits) for value in vector]


def _group_indices(mesh_service, human, group_name):
    if human.vertex_groups.get(group_name) is None:
        return []
    try:
        return [pair[0] for pair in mesh_service.find_vertices_in_vertex_group(human, group_name)]
    except Exception:
        index = human.vertex_groups[group_name].index
        return [
            vertex.index
            for vertex in human.data.vertices
            if any(group.group == index and group.weight > 0.0 for group in vertex.groups)
        ]


def _mean_z(coords, indices):
    if not indices:
        return None
    return sum(coords[index].z for index in indices) / float(len(indices))


def _mean_x(coords, indices):
    if not indices:
        return None
    return sum(coords[index].x for index in indices) / float(len(indices))


def _mean_point(coords, indices):
    if not indices:
        return None
    total = Vector((0.0, 0.0, 0.0))
    for index in indices:
        total += coords[index]
    return total / float(len(indices))


def _points_bbox(coords, indices):
    if not indices:
        raise ValueError("Region has no vertices")
    xs = [coords[index].x for index in indices]
    ys = [coords[index].y for index in indices]
    zs = [coords[index].z for index in indices]
    minimum = Vector((min(xs), min(ys), min(zs)))
    maximum = Vector((max(xs), max(ys), max(zs)))
    return {
        "min": minimum,
        "max": maximum,
        "center": (minimum + maximum) * 0.5,
        "dimensions": maximum - minimum,
        "vertices": len(indices),
    }


def _bbox_dict(box):
    return {
        "min": _round_vec(box["min"]),
        "max": _round_vec(box["max"]),
        "center": _round_vec(box["center"]),
        "dimensions": _round_vec(box["dimensions"]),
        "vertices": int(box.get("vertices", 0)),
    }


def _region_points(human, services, region, coords, body, bbox, warnings):
    mesh_service = services["MeshService"]
    body_set = set(body)
    height = bbox["dimensions"].z
    center_x = bbox["center"].x

    if region in {"torso", "face"}:
        neck_indices = _group_indices(mesh_service, human, "joint-neck")
        pelvis_indices = _group_indices(mesh_service, human, "joint-pelvis")
        neck_z = _mean_z(coords, neck_indices)
        pelvis_z = _mean_z(coords, pelvis_indices)
        if region == "face":
            if neck_z is None and not _group_indices(mesh_service, human, "joint-jaw"):
                raise ValueError("Missing joint-neck/joint-jaw vertex groups for face region")
        if region == "torso":
            if neck_z is None or pelvis_z is None:
                raise ValueError("Missing joint-neck/joint-pelvis vertex groups for torso region")
        if region == "face":
            ear_indices = _group_indices(mesh_service, human, "ears")
            if not ear_indices:
                warnings.append("Vertex group 'ears' missing; face region excludes ears")
            jaw_indices = _group_indices(mesh_service, human, "joint-jaw")
            jaw_z = _mean_z(coords, jaw_indices)
            if jaw_z is None:
                warnings.append("Vertex group 'joint-jaw' missing; face region uses neck anchor")
            face_floor = (jaw_z if jaw_z is not None else neck_z) - height * 0.015
            selected = [
                index
                for index in (body_set | set(ear_indices))
                if coords[index].z >= face_floor
            ]
            if not selected:
                selected = [
                    index for index in body if coords[index].z >= bbox["max"].z - height * 0.2
                ]
            return selected
        shoulder_l = _mean_x(coords, _group_indices(mesh_service, human, "joint-l-shoulder"))
        shoulder_r = _mean_x(coords, _group_indices(mesh_service, human, "joint-r-shoulder"))
        if shoulder_l is None and shoulder_r is None:
            warnings.append(
                "Shoulder joint groups missing; torso region uses proportional width fallback"
            )
        shoulder_x = (
            max(
                abs(value - center_x)
                for value in (shoulder_l, shoulder_r)
                if value is not None
            )
            if (shoulder_l is not None or shoulder_r is not None)
            else height * 0.12
        )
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
        if not nails:
            warnings.append(
                "Vertex group 'fingernails' missing; %s region uses proportional fallback" % region
            )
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

    raise ValueError(
        "Unknown region %r. Use face, torso, hands, hand_l or hand_r." % region
    )


def _ratio(value, body_height):
    if value is None or body_height is None or body_height <= 0:
        return None
    return round(float(value) / float(body_height), 6)


def run(payload=None, object=None, regions=None, **_):
    try:
        payload = mc.merge_payload(payload, object=object)
        if regions is not None:
            payload["regions"] = regions
        regions_value = payload.get("regions", STANDARD_REGIONS)
        if isinstance(regions_value, str):
            regions_value = mc.json_value(regions_value, "regions")
            if isinstance(regions_value, str):
                regions_value = [regions_value]
        if not isinstance(regions_value, (list, tuple)):
            raise ValueError("regions must be a list of region names")
        region_names = []
        for name in regions_value:
            key = str(name).lower()
            if key not in STANDARD_REGIONS:
                raise ValueError(
                    "Unknown region %r. Use face, torso, hands, hand_l or hand_r." % name
                )
            if key not in region_names:
                region_names.append(key)

        services = mc.get_services()
        human = mc.get_human(payload)
        mesh_service = services["MeshService"]
        coords = mc.evaluated_vertex_coordinates(human)
        if not coords:
            raise ValueError("%r has no evaluated vertices" % human.name)

        warnings = []
        missing_groups = []
        body = _group_indices(mesh_service, human, "body")
        if not body:
            warnings.append("Vertex group 'body' missing; using all evaluated vertices")
            missing_groups.append("body")
            body = list(range(len(coords)))
        bbox = _points_bbox(coords, body)
        for group_name in (
            "joint-jaw",
            "joint-pelvis",
            "joint-neck",
            "joint-l-shoulder",
            "joint-r-shoulder",
            "ears",
            "fingernails",
        ):
            if human.vertex_groups.get(group_name) is None and group_name not in missing_groups:
                missing_groups.append(group_name)

        body_height = float(bbox["dimensions"].z)
        jaw_indices = _group_indices(mesh_service, human, "joint-jaw")
        jaw_anchor = _mean_point(coords, jaw_indices)
        head_height = None
        head_ratio = None
        if jaw_anchor is None:
            warnings.append(
                "Vertex group 'joint-jaw' missing; head_height and head_height_ratio are null"
            )
        else:
            head_height = round(float(bbox["max"].z - jaw_anchor.z), 5)
            head_ratio = _ratio(head_height, body_height)

        shoulder_l = _mean_point(
            coords, _group_indices(mesh_service, human, "joint-l-shoulder")
        )
        shoulder_r = _mean_point(
            coords, _group_indices(mesh_service, human, "joint-r-shoulder")
        )
        shoulder_width = None
        shoulder_ratio = None
        if shoulder_l is None or shoulder_r is None:
            warnings.append(
                "Vertex groups 'joint-l-shoulder'/'joint-r-shoulder' missing; "
                "shoulder_width and shoulder_width_ratio are null"
            )
        else:
            shoulder_width = round(float(abs(shoulder_l.x - shoulder_r.x)), 5)
            shoulder_ratio = _ratio(shoulder_width, body_height)

        pelvis_indices = _group_indices(mesh_service, human, "joint-pelvis")
        pelvis_anchor = _mean_point(coords, pelvis_indices)
        hip_width = None
        hip_ratio = None
        leg_length = None
        leg_ratio = None
        if pelvis_anchor is None:
            warnings.append(
                "Vertex group 'joint-pelvis' missing; hip_width, leg_length and their "
                "ratios are null"
            )
        else:
            band = max(body_height * HIP_BAND_FRACTION, 1e-5)
            if shoulder_width is not None:
                x_limit = max(shoulder_width * 0.85, body_height * 0.10)
            else:
                x_limit = body_height * 0.15
            band_indices = [
                index
                for index in body
                if abs(coords[index].z - pelvis_anchor.z) <= band
                and abs(coords[index].x - bbox["center"].x) <= x_limit
            ]
            if band_indices:
                xs = [coords[index].x for index in band_indices]
                hip_width = round(float(max(xs) - min(xs)), 5)
                hip_ratio = _ratio(hip_width, body_height)
            else:
                warnings.append(
                    "No body vertices found in pelvis band; hip_width is null"
                )
            leg_length = round(float(pelvis_anchor.z - bbox["min"].z), 5)
            leg_ratio = _ratio(leg_length, body_height)

        region_boxes = {}
        for region_name in region_names:
            indices = _region_points(
                human, services, region_name, coords, body, bbox, warnings
            )
            region_boxes[region_name] = _bbox_dict(_points_bbox(coords, indices))

        measurements = {
            "head_height": head_height,
            "head_height_ratio": head_ratio,
            "shoulder_width": shoulder_width,
            "shoulder_width_ratio": shoulder_ratio,
            "hip_width": hip_width,
            "hip_width_ratio": hip_ratio,
            "leg_length": leg_length,
            "leg_length_ratio": leg_ratio,
        }
        ratios = {
            "head_height": head_ratio,
            "shoulder_width": shoulder_ratio,
            "hip_width": hip_ratio,
            "leg_length": leg_ratio,
        }
        scene = bpy.context.scene
        unit_settings = scene.unit_settings
        anchors = {
            "jaw": _round_vec(jaw_anchor) if jaw_anchor is not None else None,
            "pelvis": _round_vec(pelvis_anchor) if pelvis_anchor is not None else None,
            "shoulder_l": _round_vec(shoulder_l) if shoulder_l is not None else None,
            "shoulder_r": _round_vec(shoulder_r) if shoulder_r is not None else None,
        }
        return {
            "ok": True,
            "object": human.name,
            "units": "scene units (meters at metric unit scale 1.0)",
            "unit_settings": {
                "system": unit_settings.system,
                "scale_length": round(float(unit_settings.scale_length), 6),
            },
            "bbox": _bbox_dict(bbox),
            "body_height": round(body_height, 5),
            "measurements": measurements,
            "ratios": ratios,
            **measurements,
            "anchors": anchors,
            "hip_band_fraction": HIP_BAND_FRACTION,
            "definitions": DEFINITIONS,
            "regions": region_boxes,
            "warnings": warnings,
            "missing_groups": missing_groups,
        }
    except Exception as exc:
        return mc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--object", default=None, help="MPFB human object name")
    parser.add_argument("--regions", nargs="+", default=None,
                        choices=STANDARD_REGIONS, help="world-space region boxes to compute")
    bx.cli(run, parser)
