# Verification and iteration

The verification loop has two independent signals:

1. **Numeric silhouette IoU** from fixed orthographic renders.
2. **Agent visual review** of shaded renders against the reference.

Use both. A high IoU with a visibly wrong face is still wrong; a low IoU on a
posed photo may be caused by perspective rather than the model.

## Camera rig

`setup_cameras.py` builds the `REF_CAMERAS` collection:

| Object | Position | Purpose |
| --- | --- | --- |
| `MPFB_CAM_PIVOT` | human origin | parent empty for the rig |
| `CAM_FRONT` | −Y | full body front |
| `CAM_BACK` | +Y | full body back |
| `CAM_LEFT` | −X | full body left |
| `CAM_RIGHT` | +X | full body right |
| `CAM_FACE` | −Y | head detail (jaw to crown) |
| `CAM_HANDS` | −Y | both hands overview |
| `CAM_HAND_L` | −Y | character left hand (+X) |
| `CAM_HAND_R` | −Y | character right hand (−X) |
| `CAM_TORSO` | −Y | chest and abdomen |
| `MPFB_KEY_LIGHT` | sun | re-aimed along each camera in `render_views` |

- All cameras are `type='ORTHO'`, square-framed, and use a margin of 1.12
  (1.35 for detail views).
- Framing is computed from the **evaluated** human bounding box, so shape keys and
  macros are included.
- Detail regions are selected from vertex groups and joint anchors: head from
  `joint-jaw` upward, torso between `joint-pelvis` and `joint-neck` limited by the
  shoulder width, hands from `fingernails` plus nearby body vertices.
- Re-running `setup_cameras` is idempotent and refreshes positions and ortho
  scales. `render_views` does this automatically unless `auto_frame=false`.
- `setup_cameras` also sets a square scene render resolution and makes `CAM_FRONT`
  the active camera. `render_views` restores the camera, resolution, world, color
  management and key light from before the call.
- The rig collection, pivot, cameras, camera data and key light are tagged as
  owned by this skill. A pre-existing `REF_CAMERAS`, `MPFB_CAM_PIVOT`, `CAM_*` or
  `MPFB_KEY_LIGHT` that this skill does not own is left untouched and reported as
  an error; rename or remove the collision first.
- Keep cameras orthographic for IoU. Perspective references are still useful for
  visual review but distort bbox-normalized IoU.

## Render passes

For each camera `render_views.py` writes:

- `<CAM>_shaded.png` — normal EEVEE material, gray world, key light aimed from the
  camera. Use this for visual review.
- `<CAM>_silhouette.png` — EEVEE with transparent film and a flat white emission
  material override. The alpha channel is the mask; RGB is not used.

Other mesh objects in the scene are hidden during rendering and restored
afterwards. Resolution defaults to 1024², samples to 16. A front shaded +
silhouette pass takes well under a second on the verified machine.

If alpha edges are noisy (hair cards, thin clothes), pass `erode: 1` to the
comparison. Erosion shrinks both masks equally, so it mostly removes anti-aliased
fringes.

## Reference segmentation

`compare_silhouette.py` handles two reference types:

- **Alpha mask** — used when 1%–99.9% of the image is transparent. This covers
  silhouette renders and transparent PNGs.
- **Background segmentation** — used for ordinary photos and opaque renders:
  1. Robustly fit a quadratic color surface to a band around the frame border,
     iteratively trimming border pixels that belong to the subject (cropped
     shoulders, feet, clothing). After trimming, the coefficients and residuals
     are refit to the final kept set, so the mask, coefficients and noise
     estimate describe the same samples.
  2. Threshold RGB distance from that surface, using the trimmed residual noise
     to pick a threshold (floor 0.09 in sRGB space).
  3. Grow a background region inward from the frame border, accepting a pixel
     when it is within `bg_tolerance` (default 0.02) of the neighbor it grew
     from. This follows smooth vignettes and gradients and stops at the subject.
  4. Foreground is the intersection: far from the fitted surface *and* not
     reachable by the background flood. The fit keeps low-contrast clothing that
     the flood alone would swallow; the flood removes gradient regions the fit
     mispredicts.
  5. Downsample to ≤320 px, keep the largest 8-connected component, upsample the
     component, and fill enclosed holes.

The expensive fit, flood and labeling work is capped at 1024 px on the longest
side for large photos; the final mask is resized back to the source dimensions so
stats and IoU use the native resolution. Alpha masks are never downscaled.

The two estimators cover the failure mode of either alone: a vignette or
bright-center studio background breaks a global color model, and a gradient
flood fill creeps into clothing that is close in color to the background.

Failure modes:

- Textured, cluttered, or multi-subject scenes are reduced to one component; a
  turn-around sheet yields whichever figure has the largest area.
- A subject that touches a corner biases the border fit; trimming limits but
  does not eliminate this.
- Very low-contrast clothing against the background can still be dropped if
  `bg_tolerance` is too high, and a strong gradient can be kept if it is too low.
- Shadows can join the subject to the floor.

The result includes `reference.extraction.source` (`alpha` or `background`),
`coverage`, and the tuned `threshold` / `background_noise` / `bg_tolerance`.
Fall back to visual review when component fraction is below 2% or above 95%, or
when the warnings say extraction is unreliable.

## IoU and normalization

Both masks are cropped to their own bounding box and stretched to a common
256×256 square. This removes translation and scale differences, so framing need
not match pixel-for-pixel. It also removes aspect-ratio information from the IoU;
the report prints each mask's aspect ratio and warns when they differ by more
than 1.25×.

Interpretation guide:

| IoU | Meaning |
| --- | --- |
| ≥ 0.95 | excellent outline agreement for a similar pose/render |
| 0.85–0.95 | good; inspect face and proportion details |
| 0.70–0.85 | meaningful mismatch; check proportions, height, limb placement |
| < 0.70 | large mismatch or bad extraction; inspect the diff image |

The report writes a diff image (`*_diff.png`): red = reference only, green =
render only, white = overlap. Use it to see which side is too wide, too tall, or
shifted.

Self-validation: compare a silhouette render to itself. Normalization is exact,
so IoU is 1.0. Comparing a shaded render (segmented by background) to the
silhouette of the same view yielded 0.975 in validation, which is the expected
residual from shading and anti-aliasing.

## Iteration loop

1. Start from a reference image or a written description.
2. `generate_human` with initial macros.
3. `setup_cameras` (or let `render_views` auto-frame).
4. `render_views` for the useful views (front plus details).
5. `compare_silhouette` against the reference.
6. Visually inspect the shaded render and the diff.
7. Decide the next change:
   - overall height/width → `height`, `weight`, `proportions`
   - masculine/feminine proportions → `gender`, `cupsize`, `firmness`
   - age → `age`
   - bulk vs tone → `muscle` and `weight`
   - face shape → `nose`, `chin`, `cheek`, `forehead`, `eyes`, `mouth` targets
   - posture/expression → expression targets
8. Apply the change with `targets` (macro or detail), re-render, re-compare.
9. Stop when IoU plateaus and the visual difference is no longer meaningful.

A macro change moves many targets and can change height, so always re-frame
cameras before comparing. `render_views` does this by default.

Per-region guidance:

| Mismatch | Targets / view |
| --- | --- |
| Face too long/short | `chin`, `forehead`, `head`, `CAM_FACE` |
| Nose shape | `nose-*` (42 targets), `CAM_FACE`, front and side |
| Eyes/eyelids | `eyes-*`, expression `eye-*`, `CAM_FACE` |
| Mouth/lips | `mouth-*`, expression `mouth-*`, `CAM_FACE` |
| Cheeks/jaw | `cheek-*`, `chin-*`, `CAM_FACE` |
| Torso | `torso-*`, `stomach-*`, `breast-*`, `CAM_TORSO` |
| Hips/legs | `hip-*`, `pelvis-*`, `legs-*`, `CAM_FRONT`/`CAM_LEFT` |
| Hands | `hands-*`, `CAM_HAND_L`/`CAM_HAND_R` |

## Limits

- Reference photos are usually perspective, posed, clothed, and lit differently.
  Bbox normalization cannot compensate for pose or camera perspective; a low IoU
  may be the reference's fault. Use visual review and prefer front-facing,
  full-body, near-orthographic references.
- Hair, clothes, and accessories are not part of the generated basemesh. IoU on a
  clothed reference will be low no matter how good the body is.
- Silhouette IoU says nothing about facial features, so always review `CAM_FACE`
  or a close crop.
- Do not delete user objects. The scripts only remove objects marked
  `mpfb_skill_generated` when `replace` is requested.
