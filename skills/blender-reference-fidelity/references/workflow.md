# Reference-driven workflow and completion gate

## Ordered build loop

1. **Probe references.** Run `reference_probe` for each useful view before
   modeling. Supply `crop`, `parts` boxes and `palette_regions`. Review the
   reference, decide acceptance thresholds and edit them explicitly in the spec.
2. **Block silhouette and masses.** Build the base body and dominant volumes
   with an ordered, idempotent build script. Render `silhouette` and `clay` with
   `render_compare`. Pass silhouette, aspect and profile checks on the assembled
   asset before detail work. Compare with `measure_human` region/ratio values
   when the asset is an MPFB character.
3. **Add secondary volumes.** Hat brim/crown, open-coat taper, sash, neckline
   and cuffs are measured against reference boxes and compared as part of the
   assembled silhouette, not just the body. Record each part's evidence path in
   the manifest.
4. **Add trim, detail and materials.** Only after silhouette passes, compare
   detail crops at native resolution. Use `sample_palette` sRGB values for
   materials, separate albedo from lighting, and verify neutral-light swatch and
   compare renders instead of flat Principled colors.
5. **Face, hair and pose.** Render closeups and a pose sheet; aim eyes, check
   hand shapes and gestures and hair mass silhouette against the reference.
6. **Checkpoint and verify.** Save `pre_final.blend` (or a runner checkpoint
   copy) before destructive apply/export. Render that saved state, then run
   `qa_check`, `fidelity_gate`, export, and `check_export --names` and include the
   results.
7. **Keep the source.** Preserve the source and ordered build script. Never
   dedupe or reduce MPFB body topology destructively. Keep references and renders
   at full resolution for visual review; contact sheets are overviews only.

## Idempotent build-script template

Use explicit names and a fixed order so reruns replace only the tool's own
objects. Do not rely on selection order or auto-generated suffixes.

```python
import bpy

PREFIX = "Hero"

def rebuild_body():
    # Replace only this script's prior generated body/parts.
    for name in list(bpy.data.objects.keys()):
        if name.startswith(PREFIX + "_") and name in bpy.context.scene.objects:
            obj = bpy.data.objects[name]
            if obj.get("hero_build_owned"):
                bpy.data.objects.remove(obj, do_unlink=True)
    # Build or load body, then name every part explicitly:
    # Hero_Body, Hero_HatBrim, Hero_Coat, Hero_Sash ...

def main():
    rebuild_body()
    # secondary volumes, then trim, materials, face and pose
    bpy.ops.wm.save_as_mainfile(filepath="/abs/pre_final.blend", copy=True)
```

Run the build script once in a saved scene or through the runner; rerunning must
produce the same names and counts without duplicate objects or stale modifiers.
Keep a saved checkpoint before any destructive apply, remesh, boolean apply or
export.

## Evidence manifest

`fidelity_gate` reads a JSON manifest (or an object payload):

```json
{
  "export_names": ["Hero_Body", "Hero_Hat", "Hero_Coat"],
  "parts": {
    "hat_brim": {
      "view": "front",
      "reference_box": [0.24, 0.04, 0.76, 0.22],
      "evidence": [
        "/abs/compare/front_v1_reference_crop.png",
        "/abs/compare/front_v1_shaded.png",
        "/abs/compare/front_v1_diff.png"
      ],
      "reviewed": true,
      "note": "Brim span 0.89 of shoulder width; front edge sits 2 mm lower than reference; reviewed front and left crops."
    }
  }
}
```

- Every required part (default: spec parts, else manifest parts) needs `view`,
  valid normalized `reference_box`, non-empty existing `evidence` files,
  `reviewed: true` and a non-empty `note`.
- Evidence and comparison files must be newer than the saved `blend` checkpoint.
  Save the checkpoint before rendering and reviewing evidence.
- `reviewed` records a human/agent visual-review attestation, not an automated
  aesthetic judgment.
- `export_names` are checked against the `check_export --names` result.

## Commands

```bash
python skills/blender-core/scripts/run_in_blender.py --tool reference_probe -- --reference /abs/ref.png --view front --parts '{"hat_brim": [0.25, 0.05, 0.75, 0.25]}' --palette-regions '{"coat": [0.3, 0.35, 0.7, 0.65]}' --out /abs/spec/reference_spec.json
python skills/blender-core/scripts/run_in_blender.py --blend hero.blend --tool render_compare -- --spec /abs/spec/reference_spec.json --objects Hero_Body Hero_Hat Hero_Coat --output-dir /abs/compare --tag v1
python skills/blender-core/scripts/run_in_blender.py --tool sample_palette -- --spec /abs/spec/reference_spec.json --view front --render /abs/compare/front_v1_shaded.png --out /abs/compare/front_v1_swatches.png
python skills/blender-core/scripts/run_in_blender.py --blend pre_final.blend --tool qa_check --require-pass -- --objects Hero_Body Hero_Hat Hero_Coat
python skills/blender-core/scripts/run_in_blender.py --tool fidelity_gate --require-pass -- --spec /abs/spec/reference_spec.json --manifest /abs/evidence_manifest.json --blend /abs/pre_final.blend --comparisons /abs/compare/front_v1_compare.json --qa /abs/qa.json
python skills/blender-core/scripts/run_in_blender.py --blend pre_final.blend --tool export_asset -- --objects Hero_Body Hero_Hat Hero_Coat --preset gltf --out //Hero.glb
python skills/blender-core/scripts/run_in_blender.py --blend pre_final.blend --tool check_export --require-pass -- --file //Hero.glb --source-objects Hero_Body Hero_Hat Hero_Coat --names Hero_Body Hero_Hat Hero_Coat
```

`render_compare` writes `front_v1_compare.json` per view; pass those paths (or
the result objects) to `fidelity_gate`. `fidelity_gate` returns `ok: true,
pass: false` for gate failures so `--require-pass` exits 3. Its warning states
that it checks evidence, metrics and review attestations, not aesthetics.

## Definition of done

- Reference spec exists with measured aspect, parts, width profile, palette and
  reviewed acceptance thresholds.
- The assembled asset (all parts, not just the body) passes fresh silhouette,
  aspect and profile comparisons for every required view; palette deltas pass
  whenever `max_palette_delta` is a number (set it to `null` only when palette
  sampling is intentionally disabled).
- Full-resolution reference crop, shaded, clay, silhouette and diff panels were
  actually inspected; detail crops were checked at native resolution for face,
  hands, trim and materials.
- Every required part has manifest evidence newer than the saved checkpoint,
  `reviewed: true` and a note describing observed differences or confirmation.
- `pre_final.blend` (or runner checkpoint copy) exists; `qa_check` passes;
  export and `check_export --names` results are included when required.
- The report names the renders/checks inspected, metrics, warnings and any
  remaining differences. Do not report "finished" with unresolved failures.
