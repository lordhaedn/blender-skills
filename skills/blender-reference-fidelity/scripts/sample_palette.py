"""Sample and compare reference/render colors in normalized image regions.

Payload::

    {
      "image": "/abs/path/reference.png",
      "regions": {"coat": [0.3, 0.35, 0.7, 0.65]},
      "render": "/abs/path/front_shaded.png",
      "colors": 4,
      "out": "/abs/path/palette_swatches.png"
    }

Alternatively pass ``spec`` and ``view`` (with optional ``region_names``) to
sample the palette regions recorded by ``reference_probe``. Transparent pixels
(alpha <= 0.5) are ignored. Colors are quantized deterministically in sRGB with
k-means seeded from sorted samples. Each dominant entry exposes ``srgb`` values
usable directly with ``build_pbr_material --color``, ``linear`` values, a hex
string and the cluster ``share``. Reference colors include the photo's lighting;
compare shading response and material variation as well as base color.

Usage:
  run_in_blender.py --tool sample_palette -- --image /abs/ref.png --regions '{"coat": [0.3, 0.35, 0.7, 0.65]}' --out /abs/swatches.png
  Blender Lab MCP: import sample_palette; result = sample_palette.run({"spec": spec, "view": "front"})
"""

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _bpyx as bx  # noqa: E402
import _reference_common as rc  # noqa: E402


def _load_json(path, name):
    if not os.path.isfile(path):
        raise ValueError("%s not found: %s" % (name, path))
    with open(path, "r", encoding="utf-8") as stream:
        return json.load(stream)


def _spec_view_data(spec_value, view_name, base_dir=None):
    spec_path = rc.resolve_path(spec_value, base=base_dir)
    spec = _load_json(spec_path, "spec")
    if not isinstance(spec, dict) or not isinstance(spec.get("views"), dict):
        raise ValueError("spec must contain a views object")
    view = view_name or "front"
    if view not in spec["views"]:
        raise ValueError(
            "View %r not found in spec. Available: %s"
            % (view, ", ".join(sorted(spec["views"])))
        )
    data = spec["views"][view]
    if not isinstance(data, dict):
        raise ValueError("spec view %r must be an object" % view)
    return spec_path, spec, view, data


def _regions_from_view(view_data):
    regions = {}
    palette = view_data.get("palette")
    if isinstance(palette, dict):
        for name, entry in palette.items():
            if isinstance(entry, dict) and "box" in entry:
                regions[name] = entry["box"]
            elif isinstance(entry, (list, tuple)):
                regions[name] = entry
    extra = view_data.get("palette_regions")
    if isinstance(extra, dict):
        for name, box in extra.items():
            regions.setdefault(name, box)
    return regions


def _resolve_related(value, spec_path):
    if not isinstance(value, str) or not value:
        return None
    expanded = os.path.expanduser(value)
    if os.path.isabs(expanded):
        return os.path.abspath(expanded)
    return os.path.abspath(os.path.join(os.path.dirname(spec_path), expanded))


def _apply_crop(pixels, crop_box):
    if crop_box is None:
        return pixels, [1.0, 1.0, 1.0, 1.0]
    normalized = rc.validate_normalized_box(crop_box, "crop")
    height, width = pixels.shape[:2]
    px0, py0, px1, py1 = rc.normalized_box_to_pixels(normalized, width, height)
    return pixels[py0:py1, px0:px1, :].copy(), normalized


def _region_map(value):
    parsed = rc.json_value(value, "regions")
    if parsed is None:
        return None
    if not isinstance(parsed, dict):
        raise ValueError("regions must be an object mapping names to boxes")
    result = {}
    for name, box in parsed.items():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("region names must be non-empty strings")
        result[name] = rc.validate_normalized_box(box, "regions.%s" % name)
    return result


def _sample_regions(pixels, regions, colors, mask=None):
    result = {}
    for name, box in regions.items():
        result[name] = rc.sample_box_palette(
            pixels, box, colors, mask=mask, name="regions.%s" % name,
            restrict_to_mask=mask is not None,
        )
    return result


def run(payload=None, image=None, regions=None, spec=None, view=None,
        region_names=None, render=None, colors=None, out=None, **_):
    try:
        payload = rc.merge_payload(
            payload,
            image=image,
            spec=spec,
            view=view,
            render=render,
            colors=colors,
            out=out,
        )
        if regions is not None:
            payload["regions"] = regions
        if region_names is not None:
            payload["region_names"] = region_names

        colors_value = int(payload.get("colors", 4))
        if colors_value < 1:
            raise ValueError("colors must be a positive integer")
        spec_info = None
        spec_dir = None
        if payload.get("spec"):
            resolved_spec = rc.resolve_path(str(payload.get("spec")))
            spec_dir = os.path.dirname(resolved_spec)
            spec_info = _spec_view_data(resolved_spec, payload.get("view"), spec_dir)
        base_dir = spec_dir or os.getcwd()

        explicit_regions = _region_map(payload.get("regions")) if payload.get("regions") is not None else None

        if payload.get("image"):
            image_path = rc.resolve_path(str(payload.get("image")), base=base_dir)
        elif spec_info is not None:
            _, _, _, view_data = spec_info
            reference_value = view_data.get("reference")
            if not reference_value:
                raise ValueError("spec view has no reference image path")
            image_path = _resolve_related(reference_value, spec_info[0])
        else:
            raise ValueError("either 'image' or 'spec' is required")

        mask = None
        mask_warning = None
        crop_box = None
        spec_view_name = None
        spec_path_value = None
        if spec_info is not None:
            spec_path_value, _, spec_view_name, view_data = spec_info
            if explicit_regions is None:
                explicit_regions = _regions_from_view(view_data)
            mask_value = view_data.get("mask")
            if mask_value:
                mask_path = _resolve_related(mask_value, spec_path_value)
                if os.path.isfile(mask_path):
                    mask_pixels, _ = rc.load_rgba_top(mask_path)
                    mask = mask_pixels[:, :, 3] > 0.5
                else:
                    mask_warning = "spec mask not found: %s; sampling without mask" % mask_path
            if payload.get("image") is None:
                crop_box = view_data.get("crop")
        if explicit_regions is None or not explicit_regions:
            raise ValueError("regions are required (or the spec view must define palette regions)")

        region_order = list(explicit_regions.keys())
        names_value = payload.get("region_names")
        if names_value is not None:
            if isinstance(names_value, str):
                names_value = rc.json_value(names_value, "region_names")
            if isinstance(names_value, str):
                names_value = [names_value]
            if not isinstance(names_value, (list, tuple)) or not names_value:
                raise ValueError("region_names must be a non-empty list")
            missing = [name for name in names_value if name not in explicit_regions]
            if missing:
                raise ValueError("unknown palette regions: %s" % ", ".join(missing))
            region_order = [str(name) for name in names_value]
            explicit_regions = {name: explicit_regions[name] for name in region_order}
        reference_pixels, size = rc.load_rgba_top(image_path)
        if crop_box is not None:
            reference_pixels, _ = _apply_crop(reference_pixels, crop_box)
        if mask is not None and mask.shape != reference_pixels.shape[:2]:
            mask_warning = (
                "spec mask size %s does not match reference size %s; ignoring mask"
                % ([mask.shape[1], mask.shape[0]],
                   [reference_pixels.shape[1], reference_pixels.shape[0]])
            )
            mask = None
        reference_regions = _sample_regions(
            reference_pixels, explicit_regions, colors_value, mask=mask
        )

        warnings = []
        if mask_warning:
            warnings.append(mask_warning)
        for name in region_order:
            if not reference_regions[name]["dominant"]:
                warnings.append("region %r has no opaque reference pixels" % name)

        render_path = None
        render_regions = None
        if payload.get("render"):
            render_path = rc.resolve_path(str(payload.get("render")), base=base_dir)
            render_pixels, _ = rc.load_rgba_top(render_path)
            render_regions = _sample_regions(render_pixels, explicit_regions, colors_value)
            for name in region_order:
                if not render_regions[name]["dominant"]:
                    warnings.append("region %r has no opaque render pixels" % name)

        region_results = {}
        deltas = []
        for name in region_order:
            entry = {
                "box": explicit_regions[name],
                "pixels": reference_regions[name]["pixels"],
                "dominant": reference_regions[name]["dominant"],
            }
            if render_regions is not None:
                entry["render"] = {
                    "pixels": render_regions[name]["pixels"],
                    "dominant": render_regions[name]["dominant"],
                }
                delta = rc.palette_delta(entry["dominant"], render_regions[name]["dominant"])
                entry["delta"] = delta
                if delta is not None:
                    deltas.append(delta)
            region_results[name] = entry

        swatch_path = None
        out_value = payload.get("out")
        if out_value is None and render_path is not None:
            out_value = os.path.splitext(image_path)[0] + "_swatches.png"
        if out_value is not None:
            swatch_path = rc.resolve_path(str(out_value), base=base_dir)
            os.makedirs(os.path.dirname(swatch_path) or ".", exist_ok=True)
            entries = [(name, region_results[name]["dominant"]) for name in region_order]
            render_entries = (
                {name: region_results[name]["render"]["dominant"] for name in region_order}
                if render_regions is not None
                else None
            )
            sheet = rc.assemble_swatch_sheet(entries, render_entries=render_entries)
            rc.save_rgba_top(swatch_path, sheet)

        result = {
            "ok": True,
            "image": image_path,
            "image_size": list(size),
            "regions": region_results,
            "region_order": region_order,
            "colors": colors_value,
            "render": render_path,
            "swatch_path": swatch_path,
            "palette_delta_max": round(max(deltas), 5) if deltas else None,
            "warnings": warnings,
        }
        if spec_info is not None:
            result["spec"] = spec_path_value
            result["view"] = spec_view_name
        return result
    except Exception as exc:
        return rc.error_result(exc)


if __name__ == "__main__":
    parser = bx.parser(__doc__)
    parser.add_argument("--payload", default=None, help="JSON payload object")
    parser.add_argument("--image", default=None, help="reference image path")
    parser.add_argument("--regions", default=None, help="JSON object of region name to normalized box")
    parser.add_argument("--spec", default=None, help="reference spec JSON path")
    parser.add_argument("--view", default=None, help="spec view name")
    parser.add_argument("--region-names", dest="region_names", nargs="+", default=None,
                        help="subset of spec palette region names")
    parser.add_argument("--render", default=None, help="rendered image path to compare against")
    parser.add_argument("--colors", type=int, default=None, help="dominant colors per region")
    parser.add_argument("--out", default=None, help="swatch sheet PNG output path")
    bx.cli(run, parser)
