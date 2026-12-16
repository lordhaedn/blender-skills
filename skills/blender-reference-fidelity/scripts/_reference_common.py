"""Shared helpers for the reference-fidelity skill.

Blender's Python bundles numpy but no PIL or scipy, so image loading, masks,
segmentation, resizing, quantization, metrics and contact-sheet assembly are
numpy-only. This module never imports MPFB.

Usage:
  Import this helper from sibling scripts; it has no command line of its own.
"""

import json
import math
import os
import re
import tempfile
import traceback
from collections import deque

import bpy
import numpy as np


def payload_dict(payload=None):
    """Return a payload mapping from a dict or a JSON object string."""
    if payload is None:
        return {}
    if isinstance(payload, dict):
        return dict(payload)
    if isinstance(payload, str):
        if not payload.strip():
            return {}
        parsed = json.loads(payload)
        if not isinstance(parsed, dict):
            raise TypeError("payload JSON must be an object")
        return parsed
    raise TypeError("payload must be a dict or a JSON object string")


def merge_payload(payload=None, **overrides):
    """Overlay non-None keyword overrides (CLI flags) on a payload mapping."""
    data = payload_dict(payload)
    for key, value in overrides.items():
        if value is not None:
            data[key] = value
    return data


def json_value(value, name="value"):
    """Parse a JSON command-line argument, leaving non-strings untouched."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError as exc:
        raise ValueError("%s must be valid JSON: %s" % (name, exc)) from exc


def error_result(exc):
    return {
        "ok": False,
        "error": "%s: %s" % (type(exc).__name__, exc),
        "traceback": traceback.format_exc(),
    }


def ensure_dir(path):
    if not path:
        raise ValueError("output path is required")
    os.makedirs(path, exist_ok=True)
    return os.path.abspath(path)


_UNSAFE_FILENAME = re.compile(r"[^A-Za-z0-9_-]+")


def sanitize_filename_component(value, fallback="output"):
    """Reduce a name or tag to a conservative ``[A-Za-z0-9_-]`` stem."""
    text = "" if value is None else str(value)
    cleaned = _UNSAFE_FILENAME.sub("_", text).strip("_")
    return cleaned or fallback


def safe_output_path(output_dir, *parts, extension=".png"):
    """Join sanitized components under ``output_dir`` and reject any escape."""
    if not output_dir:
        raise ValueError("output_dir is required")
    root = os.path.abspath(output_dir)
    names = [sanitize_filename_component(part, "part") for part in parts if part not in (None, "")]
    if not names:
        raise ValueError("output name requires at least one component")
    name = "_".join(names) + extension
    target = os.path.abspath(os.path.join(root, name))
    if os.path.commonpath([root, target]) != root:
        raise ValueError("Refusing to write outside output_dir: %r" % target)
    return target


def contained_path(root, path, name="path"):
    """Resolve ``path`` and require it to stay inside ``root``."""
    if not root:
        raise ValueError("output directory is required")
    root_abs = os.path.abspath(root)
    if not path:
        raise ValueError("%s is required" % name)
    if not isinstance(path, str):
        raise ValueError("%s must be a string path" % name)
    expanded = os.path.expanduser(path)
    candidate = os.path.abspath(expanded if os.path.isabs(expanded) else os.path.join(root_abs, expanded))
    if os.path.commonpath([root_abs, candidate]) != root_abs:
        raise ValueError("Refusing to write %s outside output directory: %r" % (name, candidate))
    if candidate == root_abs:
        raise ValueError("%s must name a file, not the directory: %r" % (name, candidate))
    return candidate


def resolve_path(value, base=None):
    """Resolve a user path to an absolute path, optionally relative to ``base``."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("path must be a non-empty string")
    expanded = os.path.expanduser(value)
    if expanded.startswith("//") and bpy.data.filepath:
        expanded = bpy.path.abspath(expanded)
    if not os.path.isabs(expanded):
        expanded = os.path.join(base or os.getcwd(), expanded)
    return os.path.abspath(expanded)


def atomic_write_json(path, data):
    """Write JSON to a temporary sibling and atomically replace ``path``."""
    path = os.path.abspath(path)
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    handle, temp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2, sort_keys=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    return path


def _to_srgb(rgb):
    return np.where(
        rgb <= 0.0031308,
        rgb * 12.92,
        1.055 * np.power(np.clip(rgb, 0.0, None), 1.0 / 2.4) - 0.055,
    )


def srgb_to_linear(color):
    values = np.asarray(color, dtype=np.float64)
    return np.where(
        values <= 0.04045,
        values / 12.92,
        np.power((values + 0.055) / 1.055, 2.4),
    )


def load_rgba(path):
    """Load an image as Blender's native RGBA float buffer (bottom-left rows)."""
    if not isinstance(path, str) or not os.path.isfile(path):
        raise ValueError("Image not found: %s" % path)
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width == 0 or height == 0:
            raise ValueError("Image has zero size: %s" % path)
        buffer = np.empty(width * height * 4, dtype=np.float32)
        image.pixels.foreach_get(buffer)
        return buffer.reshape(height, width, 4), [int(width), int(height)]
    finally:
        bpy.data.images.remove(image)


def load_rgba_top(path):
    """Load an image with row 0 at the top (normalized top-left convention)."""
    pixels, size = load_rgba(path)
    return pixels[::-1].copy(), size


def save_rgba_raw(path, rgba):
    """Save a bottom-left RGBA float array as PNG and return the absolute path."""
    path = os.path.abspath(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    array = np.ascontiguousarray(rgba, dtype=np.float32)
    height, width = array.shape[:2]
    image = bpy.data.images.new("REF_RGBA", width=width, height=height, alpha=True)
    try:
        image.pixels.foreach_set(array.ravel())
        image.filepath_raw = path
        image.file_format = "PNG"
        image.save()
    finally:
        bpy.data.images.remove(image)
    return path


def save_rgba_top(path, rgba_top):
    """Save a top-left RGBA float array as PNG."""
    return save_rgba_raw(path, np.ascontiguousarray(rgba_top, dtype=np.float32)[::-1])


def image_size(path):
    if not isinstance(path, str) or not os.path.isfile(path):
        raise ValueError("Image not found: %s" % path)
    if os.path.getsize(path) == 0:
        raise ValueError("Image is empty: %s" % path)
    image = bpy.data.images.load(path, check_existing=False)
    try:
        width, height = image.size
        if width == 0 or height == 0:
            raise ValueError("Image has zero size: %s" % path)
        return [int(width), int(height)]
    finally:
        bpy.data.images.remove(image)


def _resize_nearest(array, out_height, out_width):
    in_height, in_width = array.shape[:2]
    if in_height == out_height and in_width == out_width:
        return array
    rows = (np.arange(out_height) * in_height / float(out_height)).astype(np.int32)
    cols = (np.arange(out_width) * in_width / float(out_width)).astype(np.int32)
    return array[rows][:, cols]


def _downscale(mask, max_dim):
    height, width = mask.shape[:2]
    scale = float(max_dim) / float(max(height, width))
    if scale >= 1.0:
        return mask
    return _resize_nearest(mask, max(1, int(height * scale)), max(1, int(width * scale)))


def resize_bilinear(rgb, out_height, out_width):
    """Resize a float array with shape (h, w) or (h, w, c)."""
    array = np.asarray(rgb, dtype=np.float32)
    squeeze = array.ndim == 2
    if squeeze:
        array = array[:, :, None]
    height, width = array.shape[:2]
    if height == 0 or width == 0:
        raise ValueError("cannot resize an empty image")
    if height == out_height and width == out_width:
        result = array.copy()
    else:
        ys = np.linspace(0.0, max(height - 1, 0), out_height, dtype=np.float32)
        xs = np.linspace(0.0, max(width - 1, 0), out_width, dtype=np.float32)
        y0 = np.floor(ys).astype(np.int32)
        x0 = np.floor(xs).astype(np.int32)
        y1 = np.minimum(y0 + 1, height - 1)
        x1 = np.minimum(x0 + 1, width - 1)
        wy = (ys - y0)[:, None, None]
        wx = (xs - x0)[None, :, None]
        top = array[y0][:, x0] * (1.0 - wx) + array[y0][:, x1] * wx
        bottom = array[y1][:, x0] * (1.0 - wx) + array[y1][:, x1] * wx
        result = top * (1.0 - wy) + bottom * wy
    if squeeze:
        return result[:, :, 0]
    return result


def _label_largest_component(mask):
    height, width = mask.shape
    visited = np.zeros_like(mask, dtype=bool)
    best = None
    best_count = 0
    offsets = [
        (-1, -1), (-1, 0), (-1, 1),
        (0, -1), (0, 1),
        (1, -1), (1, 0), (1, 1),
    ]
    for start_y in range(height):
        row = mask[start_y]
        for start_x in np.nonzero(row & ~visited[start_y])[0]:
            if visited[start_y, start_x]:
                continue
            component = np.zeros_like(mask, dtype=bool)
            stack = [(start_y, int(start_x))]
            visited[start_y, start_x] = True
            count = 0
            while stack:
                y, x = stack.pop()
                component[y, x] = True
                count += 1
                for dy, dx in offsets:
                    ny, nx = y + dy, x + dx
                    if (
                        0 <= ny < height
                        and 0 <= nx < width
                        and mask[ny, nx]
                        and not visited[ny, nx]
                    ):
                        visited[ny, nx] = True
                        stack.append((ny, nx))
            if count > best_count:
                best_count = count
                best = component
    if best is None:
        return np.zeros_like(mask, dtype=bool), 0
    return best, best_count


def _fill_holes(mask):
    height, width = mask.shape
    background = ~mask
    reachable = np.zeros_like(mask, dtype=bool)
    queue = deque()
    for x in range(width):
        for y in (0, height - 1):
            if background[y, x] and not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    for y in range(height):
        for x in (0, width - 1):
            if background[y, x] and not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if (
                0 <= ny < height
                and 0 <= nx < width
                and background[ny, nx]
                and not reachable[ny, nx]
            ):
                reachable[ny, nx] = True
                queue.append((ny, nx))
    return mask | (background & ~reachable)


def _dilate(mask):
    padded = np.pad(mask, 1, mode="constant", constant_values=False)
    height, width = mask.shape
    result = np.zeros_like(mask, dtype=bool)
    for dy in range(3):
        for dx in range(3):
            result |= padded[dy : dy + height, dx : dx + width]
    return result


def erode_mask(mask, iterations):
    result = mask
    for _ in range(iterations):
        result = ~_dilate(~result)
    return result


def _design_matrix(nx, ny):
    """Quadratic basis: linear ramps plus radial/vignette curvature."""
    return np.stack(
        [np.ones_like(nx), nx, ny, nx * nx, nx * ny, ny * ny],
        axis=-1,
    )


def _eval_poly(coef, nx, ny):
    c = coef.astype(np.float32)
    return (
        c[0]
        + c[1] * nx[..., None]
        + c[2] * ny[..., None]
        + c[3] * (nx * nx)[..., None]
        + c[4] * (nx * ny)[..., None]
        + c[5] * (ny * ny)[..., None]
    )


def _robust_border_fit(rgb, border, keep_fraction=0.55, iterations=4):
    """Fit a smooth background surface to border pixels, trimming foreground."""
    ys, xs = np.nonzero(border)
    samples = rgb[ys, xs]
    height, width = rgb.shape[:2]
    nx = (xs.astype(np.float32) / max(width - 1, 1)) * 2.0 - 1.0
    ny = (ys.astype(np.float32) / max(height - 1, 1)) * 2.0 - 1.0
    design = _design_matrix(nx, ny)
    min_keep = design.shape[1] + 8
    keep = np.ones(samples.shape[0], dtype=bool)
    coef = None
    residual = np.zeros(samples.shape[0], dtype=np.float32)
    for _ in range(iterations):
        if keep.sum() < min_keep:
            break
        coef, _, _, _ = np.linalg.lstsq(design[keep], samples[keep], rcond=None)
        residual = np.linalg.norm(samples - design @ coef, axis=1)
        cutoff = max(float(np.percentile(residual, keep_fraction * 100.0)), 1e-4)
        next_keep = residual <= cutoff
        if next_keep.sum() < min_keep:
            break
        keep = next_keep
    fit_mask = keep if keep.sum() >= min_keep else np.ones(samples.shape[0], dtype=bool)
    coef, _, _, _ = np.linalg.lstsq(design[fit_mask], samples[fit_mask], rcond=None)
    residual = np.linalg.norm(samples - design @ coef, axis=1)
    return coef, residual, keep


def _area_downscale(rgb, max_dim):
    """Average-pool an RGB image so fine noise does not drive the flood fill."""
    height, width = rgb.shape[:2]
    if max(height, width) <= max_dim:
        return rgb.copy()
    factor = int(np.ceil(max(height, width) / float(max_dim)))
    usable_h = (height // factor) * factor
    usable_w = (width // factor) * factor
    cropped = rgb[:usable_h, :usable_w]
    return cropped.reshape(
        usable_h // factor, factor, usable_w // factor, factor, 3
    ).mean(axis=(1, 3)).astype(np.float32)


def _flood_background(rgb, tolerance):
    """Grow a background region inward from the frame border."""
    height, width = rgb.shape[:2]
    reachable = np.zeros((height, width), dtype=bool)
    queue = deque()
    for x in range(width):
        for y in (0, height - 1):
            if not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    for y in range(height):
        for x in (0, width - 1):
            if not reachable[y, x]:
                reachable[y, x] = True
                queue.append((y, x))
    while queue:
        y, x = queue.popleft()
        color = rgb[y, x]
        for ny, nx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= ny < height and 0 <= nx < width and not reachable[ny, nx]:
                if np.abs(rgb[ny, nx] - color).max() <= tolerance:
                    reachable[ny, nx] = True
                    queue.append((ny, nx))
    return reachable


SEGMENT_MAX_DIM = 1024


def _segment_background(pixels, bg_tolerance=0.02, max_dim=SEGMENT_MAX_DIM):
    """Segment an opaque image against its background."""
    source_height, source_width = pixels.shape[:2]
    rgb = _area_downscale(_to_srgb(np.clip(pixels[:, :, :3], 0.0, 1.0)), max_dim)
    height, width = rgb.shape[:2]
    band = max(2, int(min(height, width) * 0.04))
    border = np.zeros((height, width), dtype=bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True

    yy, xx = np.mgrid[0:height, 0:width]
    nx = (xx.astype(np.float32) / max(width - 1, 1)) * 2.0 - 1.0
    ny = (yy.astype(np.float32) / max(height - 1, 1)) * 2.0 - 1.0

    coef, residual, keep = _robust_border_fit(rgb, border)
    background = np.clip(_eval_poly(coef, nx, ny), 0.0, 1.0)
    distance = np.linalg.norm(rgb - background, axis=2)

    kept_residual = residual[keep] if keep.any() else residual
    noise = float(np.percentile(kept_residual, 99.0))
    threshold = max(0.09, noise * 1.6 + 0.03)

    reachable = _flood_background(_area_downscale(rgb, 320), bg_tolerance)
    reachable = _resize_nearest(reachable, height, width)
    mask = (distance > threshold) & ~reachable

    component, count = _label_largest_component(_downscale(mask, 320))
    if count == 0:
        return np.zeros((source_height, source_width), dtype=bool), {
            "threshold": round(threshold, 4),
            "background_noise": round(noise, 4),
            "bg_tolerance": bg_tolerance,
            "component_count": 0,
            "coverage": 0.0,
        }
    component = _fill_holes(component)
    component = _resize_nearest(component, height, width)
    mask = component & mask
    coverage = float(mask.mean())

    retries = 0
    while coverage > 0.9 and retries < 3:
        retries += 1
        threshold *= 1.5
        mask = (distance > threshold) & ~reachable
        component, count = _label_largest_component(_downscale(mask, 320))
        if count == 0:
            break
        component = _fill_holes(component)
        component = _resize_nearest(component, height, width)
        mask = component & mask
        coverage = float(mask.mean())

    mask = _resize_nearest(mask, source_height, source_width)
    return mask, {
        "threshold": round(threshold, 4),
        "background_noise": round(noise, 4),
        "bg_tolerance": bg_tolerance,
        "component_count": count,
        "coverage": round(float(mask.mean()), 5),
        "retries": retries,
    }


def mask_from_pixels(pixels, mode="auto", bg_tolerance=0.02):
    """Return ``(mask, info)`` using alpha or background segmentation."""
    if mode not in {"auto", "alpha", "background"}:
        raise ValueError("segment mode must be auto, alpha or background")
    alpha = pixels[:, :, 3]
    transparent = float((alpha < 0.5).mean())
    if mode == "auto":
        mode = "alpha" if 0.01 < transparent < 0.999 else "background"
    if mode == "alpha":
        return alpha > 0.5, {"source": "alpha", "transparent_fraction": round(transparent, 4)}
    mask, info = _segment_background(pixels, bg_tolerance)
    info["source"] = "background"
    return mask, info


def mask_bbox(mask):
    """Return inclusive pixel bbox ``[x0, y0, x1, y1]`` for a top-left mask."""
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]


def mask_stats(mask, image_size):
    height, width = mask.shape
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return {
            "bbox": None,
            "aspect": None,
            "component_fraction": 0.0,
            "pixels": 0,
            "size": list(image_size),
        }
    bbox = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
    bbox_width = bbox[2] - bbox[0] + 1
    bbox_height = bbox[3] - bbox[1] + 1
    return {
        "bbox": bbox,
        "aspect": round(float(bbox_width) / float(bbox_height), 4),
        "component_fraction": round(float(mask.mean()), 5),
        "pixels": int(mask.sum()),
        "size": list(image_size),
    }


def normalize_mask(mask, size):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return np.zeros((size, size), dtype=bool)
    cropped = mask[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    return _resize_nearest(cropped, size, size)


def width_profile(mask, samples=32):
    """Sample normalized silhouette widths at evenly spaced height bands.

    ``mask`` is top-left oriented. Widths are divided by the subject's own
    bounding-box height so profiles compare independent of resolution; height
    fractions run from 0 at the top of the subject to 1 at the bottom.
    """
    samples = int(samples)
    if samples < 2:
        raise ValueError("profile samples must be at least 2")
    bbox = mask_bbox(mask)
    if bbox is None:
        return [
            {"height_fraction": round((index + 0.5) / samples, 6), "width_fraction": 0.0}
            for index in range(samples)
        ]
    x0, y0, x1, y1 = bbox
    subject_width = x1 - x0 + 1
    subject_height = y1 - y0 + 1
    profile = []
    for index in range(samples):
        hf = (index + 0.5) / float(samples)
        row_index = y0 + min(subject_height - 1, int(hf * subject_height))
        row = mask[row_index, x0 : x0 + subject_width]
        if row.any():
            nonzero = np.nonzero(row)[0]
            row_width = int(nonzero[-1] - nonzero[0] + 1)
        else:
            row_width = 0
        profile.append(
            {
                "height_fraction": round(hf, 6),
                "width_fraction": round(float(row_width) / float(subject_height), 6),
            }
        )
    return profile


def _profile_arrays(profile):
    heights, widths = [], []
    for entry in profile or []:
        heights.append(float(entry["height_fraction"]))
        widths.append(float(entry["width_fraction"]))
    if not heights:
        return np.zeros(0, dtype=np.float64), np.zeros(0, dtype=np.float64)
    order = np.argsort(heights)
    return np.asarray(heights, dtype=np.float64)[order], np.asarray(widths, dtype=np.float64)[order]


def profile_max_error(reference_profile, render_profile):
    """Maximum width-profile difference interpolated onto the reference heights."""
    ref_h, ref_w = _profile_arrays(reference_profile)
    ren_h, ren_w = _profile_arrays(render_profile)
    if len(ref_h) == 0 or len(ren_h) == 0:
        return 1.0
    if len(ref_h) == len(ren_h) and np.allclose(ref_h, ren_h, atol=1e-4):
        return round(float(np.max(np.abs(ref_w - ren_w))), 6)
    interpolated = np.interp(ref_h, ren_h, ren_w)
    return round(float(np.max(np.abs(ref_w - interpolated))), 6)


def save_mask_diff(reference_mask, render_mask, path):
    height, width = reference_mask.shape
    rgb = np.zeros((height, width, 3), dtype=np.float32)
    rgb[reference_mask] = (0.85, 0.15, 0.15)
    rgb[render_mask] = (0.15, 0.75, 0.25)
    both = reference_mask & render_mask
    rgb[both] = (0.95, 0.95, 0.95)
    rgba = np.ones((height, width, 4), dtype=np.float32)
    rgba[:, :, :3] = rgb
    return save_rgba_raw(path, rgba)


def compare_pixels(
    reference_pixels,
    reference_size,
    render_pixels,
    render_size,
    reference_mode="auto",
    render_mode="auto",
    bg_tolerance=0.02,
    erode=0,
    size=256,
    profile_samples=32,
    save_diff=True,
    diff_path=None,
):
    """Compare two RGBA buffers using bbox-normalized IoU and width profiles."""
    if size < 8:
        raise ValueError("size must be at least 8")
    if erode < 0:
        raise ValueError("erode must be zero or greater")
    if not 0.0 <= bg_tolerance <= 1.0:
        raise ValueError("bg_tolerance must be between 0 and 1")
    if int(profile_samples) < 2:
        raise ValueError("profile_samples must be at least 2")
    reference_mask, reference_info = mask_from_pixels(
        reference_pixels, reference_mode, bg_tolerance
    )
    render_mask, render_info = mask_from_pixels(
        render_pixels, render_mode, bg_tolerance
    )
    if erode > 0:
        reference_mask = erode_mask(reference_mask, erode)
        render_mask = erode_mask(render_mask, erode)

    reference_stats = mask_stats(reference_mask, reference_size)
    render_stats = mask_stats(render_mask, render_size)
    reference_norm = normalize_mask(reference_mask, size)
    render_norm = normalize_mask(render_mask, size)
    intersection = int(np.logical_and(reference_norm, render_norm).sum())
    union = int(np.logical_or(reference_norm, render_norm).sum())
    iou = float(intersection) / float(union) if union else 0.0

    warnings = []
    for label, stats in (("reference", reference_stats), ("render", render_stats)):
        fraction = stats["component_fraction"]
        if fraction == 0.0:
            warnings.append("%s mask is empty" % label)
        elif fraction < 0.02:
            warnings.append(
                "%s mask covers only %.2f%% of the frame; segmentation may have failed"
                % (label, fraction * 100.0)
            )
        elif fraction > 0.95:
            warnings.append(
                "%s mask covers %.2f%% of the frame; background extraction likely failed"
                % (label, fraction * 100.0)
            )
    reference_aspect = reference_stats["aspect"]
    render_aspect = render_stats["aspect"]
    aspect_delta = None
    if reference_aspect is not None and render_aspect is not None:
        aspect_delta = round(abs(float(reference_aspect) - float(render_aspect)), 4)
        ratio = max(reference_aspect, render_aspect) / min(reference_aspect, render_aspect)
        if ratio > 1.25:
            warnings.append(
                "Aspect ratios differ by %.2fx; bbox normalization hides proportion "
                "differences, so inspect the shaded render visually" % ratio
            )
    if iou < 0.85 and union:
        warnings.append(
            "IoU %.3f is low; defer to visual review of the shaded render" % iou
        )
    if reference_info.get("source") == "background":
        warnings.append(
            "Reference was segmented by background color; change the background or "
            "pass a mask if extraction looks wrong"
        )

    reference_profile = width_profile(reference_mask[::-1].copy(), profile_samples)
    render_profile = width_profile(render_mask[::-1].copy(), profile_samples)
    profile_error = profile_max_error(reference_profile, render_profile)

    written_diff = None
    if save_diff:
        if diff_path is None:
            raise ValueError("diff_path is required when save_diff is true")
        written_diff = save_mask_diff(reference_norm, render_norm, diff_path)

    return {
        "ok": True,
        "iou": round(iou, 5),
        "intersection": intersection,
        "union": union,
        "normalized_size": size,
        "aspect_ratios": {
            "reference": reference_aspect,
            "render": render_aspect,
            "delta": aspect_delta,
        },
        "aspect_delta": aspect_delta,
        "reference_profile": reference_profile,
        "render_profile": render_profile,
        "profile_max_error": profile_error,
        "reference": {
            "extraction": reference_info,
            "stats": reference_stats,
        },
        "render": {
            "extraction": render_info,
            "stats": render_stats,
        },
        "diff_path": written_diff,
        "warnings": warnings,
    }


def validate_normalized_box(box, name="box"):
    """Validate a normalized top-left box ``[x0, y0, x1, y1]`` in [0, 1]."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError("%s must be [x0, y0, x1, y1]" % name)
    values = []
    for index, value in enumerate(box):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("%s[%d] must be a number" % (name, index))
        number = float(value)
        if not math.isfinite(number) or number < 0.0 or number > 1.0:
            raise ValueError("%s[%d] must be within [0, 1]" % (name, index))
        values.append(number)
    x0, y0, x1, y1 = values
    if not x0 < x1 or not y0 < y1:
        raise ValueError("%s must satisfy x0 < x1 and y0 < y1" % name)
    return values


def normalized_box_to_pixels(box, width, height):
    x0, y0, x1, y1 = validate_normalized_box(box)
    px0 = max(0, min(width - 1, int(math.floor(x0 * width))))
    px1 = max(px0 + 1, min(width, int(math.ceil(x1 * width))))
    py0 = max(0, min(height - 1, int(math.floor(y0 * height))))
    py1 = max(py0 + 1, min(height, int(math.ceil(y1 * height))))
    return px0, py0, px1, py1


def rgb_to_hex(rgb):
    values = [int(round(max(0.0, min(1.0, float(channel))) * 255.0)) for channel in rgb]
    return "#%02X%02X%02X" % tuple(values)


def quantize_colors(samples_rgb, colors=4):
    """Deterministically quantize sRGB samples with seeded k-means."""
    colors = int(colors)
    if colors < 1:
        raise ValueError("colors must be a positive integer")
    samples = np.clip(np.asarray(samples_rgb, dtype=np.float64).reshape(-1, 3), 0.0, 1.0)
    if len(samples) == 0:
        return []
    max_samples = 50000
    if len(samples) > max_samples:
        step = int(math.ceil(len(samples) / float(max_samples)))
        samples = samples[::step]
    order = np.lexsort((samples[:, 2], samples[:, 1], samples[:, 0]))
    samples = samples[order]
    k = min(colors, len(samples))
    indices = ((np.arange(k) + 0.5) * len(samples) / float(k)).astype(np.int32)
    indices = np.clip(indices, 0, len(samples) - 1)
    centers = samples[indices].copy()
    labels = np.zeros(len(samples), dtype=np.int32)
    for _ in range(25):
        distances = np.sum((samples[:, None, :] - centers[None, :, :]) ** 2, axis=2)
        labels = np.argmin(distances, axis=1)
        updated = centers.copy()
        for cluster in range(k):
            members = labels == cluster
            if members.any():
                updated[cluster] = samples[members].mean(axis=0)
        if np.allclose(updated, centers, atol=1e-7):
            centers = updated
            break
        centers = updated
    distances = np.sum((samples[:, None, :] - centers[None, :, :]) ** 2, axis=2)
    labels = np.argmin(distances, axis=1)
    counts = np.bincount(labels, minlength=k)
    total = float(len(samples))
    ranked = []
    for cluster in range(k):
        count = int(counts[cluster]) if cluster < len(counts) else 0
        if count <= 0:
            continue
        srgb = np.clip(centers[cluster], 0.0, 1.0)
        linear = np.clip(srgb_to_linear(srgb), 0.0, 1.0)
        share = round(count / total, 4)
        hex_value = rgb_to_hex(srgb)
        entry = {
            "srgb": [round(float(v), 4) for v in srgb],
            "linear": [round(float(v), 4) for v in linear],
            "hex": hex_value,
            "share": share,
        }
        ranked.append((share, hex_value, entry))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in ranked]


def sample_box_palette(
    pixels_top, box, colors=4, mask=None, name="box", restrict_to_mask=True
):
    """Sample dominant sRGB colors inside a normalized top-left box."""
    values = validate_normalized_box(box, name)
    height, width = pixels_top.shape[:2]
    x0, y0, x1, y1 = normalized_box_to_pixels(values, width, height)
    region = pixels_top[y0:y1, x0:x1, :]
    alpha = region[:, :, 3]
    keep = alpha > 0.5
    if mask is not None and restrict_to_mask:
        mask_region = mask[y0:y1, x0:x1].astype(bool)
        keep &= mask_region
    count = int(keep.sum())
    if count == 0:
        return {"box": values, "pixels": 0, "dominant": []}
    rgb = np.clip(region[:, :, :3][keep], 0.0, 1.0)
    srgb = _to_srgb(rgb)
    return {
        "box": values,
        "pixels": count,
        "dominant": quantize_colors(srgb, colors),
    }


def palette_delta(reference_dominant, render_dominant):
    """Weighted nearest-color distance between two palettes in sRGB."""
    if not reference_dominant or not render_dominant:
        return None
    ref_colors = np.asarray([entry["srgb"] for entry in reference_dominant], dtype=np.float64)
    ref_weights = np.asarray([entry["share"] for entry in reference_dominant], dtype=np.float64)
    ren_colors = np.asarray([entry["srgb"] for entry in render_dominant], dtype=np.float64)
    ren_weights = np.asarray([entry["share"] for entry in render_dominant], dtype=np.float64)
    if ref_weights.sum() <= 0 or ren_weights.sum() <= 0:
        return None
    ref_weights = ref_weights / ref_weights.sum()
    ren_weights = ren_weights / ren_weights.sum()

    def _nearest(source, target, weights):
        distances = np.sqrt(np.sum((source[:, None, :] - target[None, :, :]) ** 2, axis=2))
        return float(np.sum(distances.min(axis=1) * weights))

    delta = 0.5 * (
        _nearest(ref_colors, ren_colors, ref_weights)
        + _nearest(ren_colors, ref_colors, ren_weights)
    )
    return round(delta, 5)


def crop_subject_panel(pixels_top, mask, mask_bbox=None):
    """Crop an image to the subject bbox and return an RGB copy."""
    bbox = mask_bbox if mask_bbox is not None else mask_bbox_from_mask(mask)
    if bbox is None:
        return np.clip(pixels_top[:, :, :3], 0.0, 1.0).copy()
    x0, y0, x1, y1 = bbox
    return np.clip(pixels_top[y0 : y1 + 1, x0 : x1 + 1, :3], 0.0, 1.0).copy()


def mask_bbox_from_mask(mask):
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return None
    return [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]


def _panel_rgb(array, background_linear=(0.05, 0.05, 0.05)):
    """Convert an RGB/RGBA linear panel into RGB, compositing alpha over a neutral background."""
    data = np.asarray(array, dtype=np.float32)
    if data.ndim != 3 or data.shape[2] < 3:
        raise ValueError("panel must have at least three channels")
    if data.shape[2] == 3:
        return np.clip(data[:, :, :3], 0.0, 1.0)
    rgb = np.clip(data[:, :, :3], 0.0, 1.0)
    alpha = np.clip(data[:, :, 3:4], 0.0, 1.0)
    background = np.asarray(background_linear, dtype=np.float32)[None, None, :]
    return rgb * alpha + background * (1.0 - alpha)


def assemble_contact_sheet(rows, panel_size=320, columns=5, pad=4):
    """Assemble top-left RGB linear panels into a grid RGBA array."""
    panel_size = int(panel_size)
    if panel_size <= 0:
        raise ValueError("panel_size must be positive")
    rows = [list(row) for row in rows]
    if not rows:
        raise ValueError("contact sheet needs at least one row")
    width = columns * panel_size + (columns + 1) * pad
    height = len(rows) * panel_size + (len(rows) + 1) * pad
    sheet = np.zeros((height, width, 4), dtype=np.float32)
    sheet[:, :, :3] = (0.03, 0.03, 0.035)
    sheet[:, :, 3] = 1.0
    for row_index, row in enumerate(rows):
        top = pad + row_index * (panel_size + pad)
        for column_index in range(columns):
            left = pad + column_index * (panel_size + pad)
            if column_index >= len(row) or row[column_index] is None:
                sheet[top : top + panel_size, left : left + panel_size, :3] = (0.01, 0.01, 0.012)
                continue
            panel = _panel_rgb(row[column_index])
            panel = resize_bilinear(panel, panel_size, panel_size)
            sheet[top : top + panel_size, left : left + panel_size, :3] = panel
    return sheet


def assemble_swatch_sheet(region_entries, render_entries=None, panel=48, columns=4, pad=6):
    """Create a neutral-background comparison sheet of palette swatches."""
    panel = int(panel)
    columns = int(columns)
    pad = int(pad)
    if panel <= 0 or columns <= 0 or pad < 0:
        raise ValueError("panel, columns and pad must be valid positive values")
    entries = list(region_entries)
    if not entries:
        raise ValueError("no palette regions to draw")
    has_render = render_entries is not None
    row_count = len(entries) * (2 if has_render else 1)
    width = columns * panel + (columns + 1) * pad
    height = row_count * panel + (row_count + 1) * pad
    background_srgb = 0.5
    background_linear = float(srgb_to_linear(background_srgb))
    sheet = np.zeros((height, width, 4), dtype=np.float32)
    sheet[:, :, :3] = background_linear
    sheet[:, :, 3] = 1.0
    missing_linear = float(srgb_to_linear(0.32))
    row_cursor = 0
    for name, reference_dominant in entries:
        palettes = [reference_dominant or []]
        if has_render:
            render_dominant = (render_entries or {}).get(name) or []
            if isinstance(render_dominant, dict):
                render_dominant = render_dominant.get("dominant") or []
            palettes.append(render_dominant)
        for palette in palettes:
            top = pad + row_cursor * (panel + pad)
            for column in range(columns):
                left = pad + column * (panel + pad)
                if column < len(palette):
                    color = np.asarray(palette[column]["srgb"], dtype=np.float64)
                    linear = np.clip(srgb_to_linear(color), 0.0, 1.0)
                else:
                    linear = np.asarray((missing_linear, missing_linear, missing_linear))
                sheet[top : top + panel, left : left + panel, :3] = linear
            row_cursor += 1
    return sheet
