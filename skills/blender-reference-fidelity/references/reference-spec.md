# Reference spec and measurement definitions

`reference_probe` writes a version 1 JSON spec atomically. An existing spec at
the same path keeps other views and any edited `acceptance` thresholds.

## Coordinate convention

- Normalized coordinates use `[0, 1]`, origin at the **top-left**, x increasing
  right and y increasing down (the same convention as the reference image as
  displayed).
- `crop` `[x0, y0, x1, y1]` is normalized in the **source** image.
- `parts` and `palette_regions` boxes are normalized within the **cropped view
  frame**. When `crop` is omitted, the view frame is the full image.
- Blender image buffers are bottom-left row order. The helpers flip y:
  `blender_row = height - 1 - top_left_row`. Detection, measurement and spec
  output all happen in top-left coordinates so results are deterministic and
  match what a reviewer sees.

## Spec schema

```json
{
  "version": 1,
  "coordinate_system": {
    "origin": "top-left",
    "x": "right",
    "y": "down",
    "range": [0, 1],
    "blender_conversion": "flip y: blender_row = height - 1 - top_left_row"
  },
  "views": {
    "front": {
      "reference": "/abs/path/ref_front.png",
      "crop": [0.0, 0.0, 1.0, 1.0],
      "mask": "/abs/spec/front_mask.png",
      "frame_size": [1024, 1536],
      "source_size": [1024, 1536],
      "aspect": 0.36,
      "bbox": [0.22, 0.05, 0.78, 0.98],
      "coverage": 0.21,
      "width_profile": [
        {"height_fraction": 0.03125, "width_fraction": 0.12}
      ],
      "profile_samples": 32,
      "parts": {
        "hat_brim": {
          "box": [0.25, 0.05, 0.75, 0.2],
          "pixel_box": [256, 77, 768, 307],
          "width": 0.5,
          "height": 0.15,
          "aspect": 3.333,
          "relative_width": 0.893,
          "relative_height": 0.161,
          "relative_area": 0.144,
          "center": [0.5, 0.125],
          "relative_center": [0.5, 0.08],
          "coverage": 0.42
        }
      },
      "palette": {
        "coat": {
          "box": [0.3, 0.35, 0.7, 0.65],
          "pixels": 12000,
          "dominant": [
            {"srgb": [0.12, 0.16, 0.22], "linear": [0.013, 0.022, 0.04], "hex": "#1F2938", "share": 0.62}
          ]
        }
      },
      "extraction": {"source": "background", "coverage": 0.21, "threshold": 0.12}
    }
  },
  "acceptance": {
    "min_iou": 0.85,
    "max_aspect_delta": 0.08,
    "max_profile_error": 0.06,
    "max_palette_delta": 0.12,
    "min_resolution": 1024
  }
}
```

Thresholds are recorded acceptance settings. Edit them explicitly in the spec
after reviewing the reference; do not silently bypass them. `fidelity_gate`
reads the same keys and fails view comparisons that do not pass. Missing
acceptance keys fall back to the defaults above. When `max_palette_delta` is a
number, comparisons must include `palette_delta` (provide palette regions or a
palette comparison); set `max_palette_delta` to `null` to disable that check.

## Measurement definitions

- **aspect**: subject bbox width in pixels / subject bbox height in pixels.
- **fidelity bbox**: normalized `[x0, y0, x1, y1]` of the subject within the
  view frame, with the right/bottom edge exclusive (`(max + 1) / size`).
- **coverage**: fraction of view-frame pixels inside the subject mask.
- **width_profile**: `size` evenly spaced height bands. `height_fraction` is
  `(index + 0.5) / size` from top to bottom. For each band the row at
  `y0 + int(height_fraction * subject_height)` is sampled and
  `width_fraction = row_span_width / subject_height` (the subject height is the
  denominator, making profiles resolution independent and sensitive to aspect).
- **profile_max_error**: maximum absolute difference between two width
  profiles, interpolating a differently sampled profile onto the reference
  height fractions.
- **aspect_delta**: `abs(reference_aspect - render_aspect)`.
- **part relative_width / relative_height**: part bbox dimension divided by the
  subject bbox dimension in normalized frame units. `relative_center` maps the
  part center into `[0, 1]` on the subject bbox.
- **palette dominant**: deterministic k-means in sRGB seeded from sorted
  samples (at most 50,000 samples). `srgb` and `linear` are in `[0, 1]`, `hex` is
  `#RRGGBB`, `share` is cluster fraction. Transparent pixels (`alpha <= 0.5`) are
  ignored; probe regions are also restricted to the subject mask.
- **palette delta**: symmetric weighted nearest-color Euclidean distance in sRGB
  between two dominant palettes (`0` identical, `~1.73` maximum). Reference
  colors include photo lighting, so inspect shading response and material
  variation too.
- **min_resolution**: checked against the longest side of both reference and
  render images; 560 px thumbnails fail a 1024 threshold.

## Segmentation limits

`compare_silhouette` and `render_compare` use the shared mask code:

- **Alpha mode** (`0.01 < transparent_fraction < 0.999` in auto mode): mask is
  `alpha > 0.5`. Renders and saved mask crops stay at native resolution.
- **Background mode** (opaque photos):
  1. Robust quadratic color surface fit to a frame-border band with iterative
     foreground trimming and refit.
  2. Distance threshold from the surface, using residual noise with a 0.09 sRGB
     floor.
  3. Gradient-following flood fill grown inward from the border with
     `bg_tolerance` (default 0.02), capped at 320 px before upsampling.
  4. Foreground is far from the surface *and* not reachable by the flood.
  5. Largest 8-connected component on a <=320 px mask, holes filled, mask resized
     back to source size. Fit/flood/label work is capped at 1024 px on the
     longest side.

Failure modes: textured/cluttered or multi-subject frames keep only the largest
component (a turn-around sheet yields one figure); a subject touching corners can
bias the border fit; low-contrast clothing can be dropped if `bg_tolerance` is
too high; strong gradients can be kept if too low; shadows can join the subject
to the floor. Warnings fire below 2% or above 95% coverage and whenever
background extraction is used. Fall back to visual review or supply a mask.

Bbox-normalized IoU removes translation and scale (and hides proportion
differences), so always read `aspect_delta`, `profile_max_error` and the diff
image. Rough IoU guide: >= 0.95 excellent, 0.85-0.95 good, 0.70-0.85 meaningful
mismatch, < 0.70 large mismatch or bad extraction. Self-comparison of a mask to
itself is exactly 1.0.

## Visual-review rules

- Judge shape before color; never judge from a contact sheet or 560 px thumbnail.
- Inspect every separate full-resolution panel: reference crop, shaded, clay,
  silhouette and diff, plus native-resolution detail crops for face, hands, trim
  and materials.
- State which renders and checks were actually inspected; report failures and
  warnings rather than hiding them.
- Contact sheets are paired overviews under matched subject framing only; they can
  hide small details and facial errors.
- A pose/perspective/clothed reference reduces IoU reliability. Keep segmentation
  warnings, aspect/profile checks and visual review explicit.
