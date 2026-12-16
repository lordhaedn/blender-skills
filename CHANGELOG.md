# Changelog

## [reference-fidelity] - 2026-12-16

- **Split reference matching from MPFB:** `blender-mpfb-character` now owns only environment checks, human generation, macro/detail/expression targets, body measurement and JSON/MHM serialization. Added `measure_human` with documented body measurements, ratios, units and world-space `focus_box` region boxes. Removed `setup_cameras`, `render_views`, `compare_silhouette` and `references/verification.md` from the skill.
- **New `blender-reference-fidelity` skill:** generic numpy-only reference matching for any assembled Blender asset without MPFB dependencies. Added `reference_probe` (normalized top-left spec, crop/part/palette measurements, atomic spec updates), `render_compare` (temporary orthographic `shaded`/`clay`/`silhouette` passes, assembled-object framing and full state restore, per-view comparison JSON and paired contact sheet), `compare_silhouette` (moved, with aspect delta, width profiles and `profile_max_error`), `sample_palette` (deterministic sRGB/linear/hex palettes, transparency handling, render deltas and swatch sheets) and `fidelity_gate` (fresh comparison thresholds, manifest part evidence/reviewed attestations, saved-blend freshness, QA and `--names` export evidence).
- **Workflow and docs:** added reference-driven staged loop, checkpoint/idempotent-build rules, evidence manifest schema and definition of done; updated workflow, clothing, hair, materials, texturing, rigging, asset-QA, interchange-QA, core routing, README, AGENTS and plugin catalogs. `check_export` now records the `--names` list for gate evidence.
- **Tests:** moved and adapted silhouette/camera/render coverage to `tests/test_reference.py`, added probe, render_compare state/cleanup/failure, palette, gate and runner `--require-pass` tests, and added real MPFB `measure_human` and removed-tool tests in `tests/test_mpfb.py`.

## [v2plus] - 2026-12-13

Fork release line, diverging from upstream 2.0.0. Summary of changes since the fork:

- **New skill:** `blender-mpfb-character` adds MPFB/MakeHuman human generation, tuning and silhouette matching.
- **Runner:** the official Blender Lab MCP add-on is preferred when a live session answers, with an automatic headless CLI fallback.
- **Performance:** asset QA retains far less Python memory and several geometry checks are 4x–6x faster; measured numbers are below.
- **Install:** the Node.js installer and npm packaging were removed in favour of the checkout installers.
- **Fork identity:** rebranded, with upstream comparisons and star claims removed and the MIT license plus a link back retained.

### Live transport

- The runner now prefers the official Blender Lab MCP add-on (`projects.blender.org/lab/blender_mcp`) when a live Blender answers its socket, and falls back to the headless CLI automatically. `--live` requires MCP and exits 2 when it is unavailable; `--cli` never probes the socket.
- Every tool runs through its own parser inside Blender, so options, defaults and `--help` JSON stay identical on both backends, except the runner-level live `--save` checkpoint. The final result reports `backend` (`mcp` or `cli`), `live_file` for MCP and a `fallback` reason when auto mode could not reach the live session.
- A live `--save` writes a checkpoint copy with `copy=True` and leaves the open scene's filepath unchanged. CLI `--save` still adopts the new filepath in that disposable process.
- `batch_process` and `check_export` always stay headless because they replace the open file; `track_camera` is live-only. `track_camera` now has a real runner entry point (`--clip`, `--focal`, `--sensor`, and the other solve options), so the positional script path reaches `run()` in a live session instead of returning a fixed error. `--blend` uses MCP only when the live file resolves to the same path. A tool failure after MCP accepted the request is never retried on the CLI.

### Character generation

- Added the `blender-mpfb-character` skill and six headless tools (`env_check`, `generate_human`, `setup_cameras`, `render_views`, `targets`, `compare_silhouette`) for MPFB/MakeHuman character generation, macro and detail-target tuning, fixed orthographic silhouette renders, reference segmentation and bounding-box-normalized IoU comparison. All tools follow the standard `run()` contract, support `--payload` and per-key flags, and appear in the runner catalog and core routing table.

### Packaging and tooling

- `validate_skills.py` now treats every underscore-prefixed script as an internal helper, matching the runner catalog and `_bpyx` convention.
- Removed the standalone installer and its package metadata. Install from a checkout with the Bash or PowerShell installer.

### Performance and memory

- Performance: vectorized texel density (`kit_check`), UV collapse detection (`uv_pack`) and the weather vertex mask (`surface_weather`); `scatter` now groups only sampled polygons; `qa_check` no longer allocates a set per triangle for z-fighting and rasterizes a bounded UV sample (`--uv-sample`, default 10000, `0` = every face). The duplicate-vertex metric now counts every extra vertex in a cluster. The UV area reduction is shared through `_bpyx.uv_area2`, and `uv_oob_pct` remains a per-loop percentage. Measured on Blender 5.3.1: texel density on 180k triangles 0.56 s → 0.09 s (6.1x), collapsed-UV ratio on 90k polygons 0.19 s → 0.04 s (4.4x), 251k-vertex weather mask 0.24 s → 0.05 s (4.9x).
- Asset QA memory and UV speed: `qa_check` now keeps world-space vertices, triangles, normals and island ids in NumPy arrays instead of Python lists and triangulates the bmesh in place, so the 300k-triangle per-object lists (~106 MB Python) become ~7 MB of vertex/triangle arrays (~14 MB with normals, object ids and island ids, >85% less). That is retained geometry; the collection-time peak is ~39 MB because the shared in-place triangulate transient (~32 MB of operator result wrappers) dominates. On a 301,088-triangle grid the metrics path drops from 1.13 s to 0.89 s, the full-run Python peak from 228 MB to 168 MB and peak RSS from 1.28 GB to 0.92 GB (the main BVH and working bmesh remain). `_uv_stats` reuses the fetched UV array for the overlap raster and the area/zero-area checks, builds cell centres by broadcasting instead of two `meshgrid` arrays, and stops once every cell is assigned and overlapped: a 90,000-face fully stacked UV layout drops from 1.16 s to 0.08 s and still reports 100/100. The z-fighting loop keeps its exact four sample points and deduplicates candidates, but now reads flat memoryviews and does the per-triangle arithmetic with Python scalars instead of NumPy temporaries, so no sample-point cache is allocated. The full 180k-triangle run with metrics, z-fighting and floating is 1.47 s → 1.69 s (about 15% over the old `mathutils` path and ~28% faster than the array-scalar version, with identical output). The remaining Python peak is the per-object topology pass (the duplicate-winding Counter and union-find lists), released before z-fighting; that is the next memory target. All QA classifications, warnings and metrics are unchanged on the fixture comparison and both 5.3.1 and 5.2.5 LTS suites.

### Tests and robustness

- Tests: `python tools/run_tests.py --live` now runs the GPU-only rendering/UI tests inside an open Blender Lab MCP session in addition to the live bridge suite, so they are no longer skipped when a GPU-backed live session is available. The GPU live suite resets the session to a factory-empty scene and therefore runs only when the session is empty, unsaved and non-dirty with one scene, or when `BAS_LIVE_RESET=1` is set (it writes a checkpoint `.blend` first); otherwise it skips with an actionable message. Reloading the test modules also drops the previous run's temporary test directory. `requires_gpu` now skips only when `BAS_SKIP_GPU=1` is set in a background `-b` process. The `track_camera` background-mode refusal moved out of the GPU tracking test into an always-run headless test.
- Robustness: headless runs have a deadline (`BLENDER_TIMEOUT`, default 300 s, `0` disables) and report a clear JSON timeout instead of hanging; `BAS_TEST_TIMEOUT` (default 1800) and `BAS_SMOKE_TIMEOUT` (default 900) guard the host test and smoke commands. `--expr` free-text capture is bounded. Test runs clean up their temporary directory.
- Added host unit tests with a fake null-delimited server and an opt-in live suite: `python tools/run_tests.py --live` skips when no MCP handshake succeeds.

### Lint and type gates

- Tooling: added `ruff` and `ty` gates with a `pyproject.toml`, a strict host type check and a generated `.github/ty-baseline.json` regression baseline. CI pins `uvx` versions, resolves the Blender checksum per version for cache keys, and uses `python` throughout.

### Documentation

- Documentation: README, AGENTS, the core and asset-QA skill guides, and the live MCP reference document the new options, environment variables and baseline refresh command.
- Added [the Blender Lab MCP reference](skills/blender-core/references/live-mcp.md) with the socket protocol, fallback matrix, verified versions, safety rules and troubleshooting.
- Updated all tool docstrings, the core skill guide, README and AGENTS guidance to name Blender Lab MCP and distinguish live-only from headless-only tools.

## [2.0.0] - 2026-12-12

### Agent workflows

- Reworked all 32 skill guides with task-specific examples, checks and recovery steps. Added Codex interface metadata and starter prompts for each skill.
- Added four specialists for camera framing, compositor effects, Gaussian splats and interchange QA. Added a packaged extension checker with an optional registration test.
- The runner discovers 45 installed background tools by name. Use `--list` for the catalog, `--tool NAME -- --help` for a JSON schema, and `--empty` to start without the factory objects.
- Re-import checks compare geometry and animation in a fresh process. For stable topology, `--frames` with `--track-vertices` measures deformation across a clip while allowing splits at UV seams.

### Upgrading from 1.x

- Update installed specialists and the core together. Existing positional script paths remain valid. An explicitly empty `--objects` list is rejected and `--save` requires a `.blend` path.
- Scripts that fail, return `ok=false` or produce no marked result now cause a nonzero runner exit. Add `--require-pass` to enforce acceptance checks. Exit 3 means the final result lacked `pass=true`. Batch tools stream per-file JSON followed by a summary.
- Run `batch_process` and `check_export` in background processes. Both replace the open file. Batch output collisions and input overwrites are rejected.
- Several generators now recognize their own output by recorded ownership. If an older object occupies the requested name, inspect it and choose a fresh name. Remove stacked material effects in reverse order. Mesh and material edits may make local copies to protect other users.

### Blender compatibility

- Verified locally on Blender 5.2.5 LTS, 5.3.0 and 5.3.1. Native Gaussian splat import requires 5.3. The scanner can inspect file headers on 5.2.
- Added a regression test for Geometry Nodes Image Texture color sampling. Recheck sRGB graphs created on 5.3.0 after upgrading to 5.3.1. See [the measured values](skills/blender-core/references/api-changes-5x.md#blender-531).
- Improved render output checks, texture baking, animation handoffs, asset budgets, unit conversions, shared-data protection and repeatable edits. CI now covers four Blender builds and a temporary project installed from a packaged archive.

## [1.4.3] - 2026-12-07
- Marketplace: claude.ai no longer rejects the plugin with "1 plugin failed validation". It refuses a plugin that has a `bin/` folder, so the installer moved out of `bin/`.
- `export_asset`: hidden, viewport-disabled, render-disabled or unselectable objects you list (for example the LODs `make_lods` hides) are revealed for the export and restored after, instead of silently dropping out of the file. `objects` in the report now lists what was really written, and objects outside the active view layer are reported in `warnings` (#27, thanks @jaredt1564).
- `smart_material`: no more `KeyError: 'Result_Color'` when a Mix node drives Base Color; the original links are restored by socket identifier (#27).
- `bake_maps`: AO and thickness hide every object outside the bake set (collision proxies, props, ground) so they cannot occlude; the all-black AO is gone, and ignored objects are listed in `ao_ignored_objects`. With `--high`, curvature is baked from the high mesh's Pointiness, which removes the false edges along UV seams; a high mesh too coarse for Pointiness falls back to the normal-derived map with a warning (#27).
- `mesh_stats`: LOD1+ and collision meshes are listed with a `role` but no longer inflate `total_tris`, `draw_calls_est` or materials; `--include-extras` restores the old count (#27).
- `make_lods`: `--mode planar` (Decimate dissolve, hard-surface) and `--mode unsubdiv`, with `--angles`. `review_shots --mode material` shows image textures when the materials have them (#27).

## [1.4.2] - 2026-12-04
- The Blender runner converts more file arguments for WSL, including texture lists, batch inputs, and inline `--flag=value` paths. Invalid runner arguments show usage, and Blender starts with factory preferences before opening an input file.
- The Bash and PowerShell installers validate selections before writing to the target. Uninstall counts actual removals.
- The documented `./install/install.sh` command works directly from a fresh clone.
- Batch conversion rejects outputs that would overwrite an input or collide across shards, reports failed loads, and gives clearer errors for empty inputs and invalid shards.
- Added Windows installer smoke checks and regression tests for WSL paths, installer rollback, and batch conversion collisions.

## [1.4.1] - 2026-12-03
- `run_in_blender`: finds a Windows Blender from WSL2, converts WSL paths for `blender.exe`; `BLENDER_EXE` still overrides (#22, thanks @sandikodev).
- Agent detection: `--agent auto` detects the agent in use (#22).

## [1.4.0] - 2026-12-01
- A command-line installer installed the skills for Claude Code, Codex, OpenCode, Gemini CLI, Copilot and Cursor (`--agent`, `--project`, `--skills`, `uninstall`, `list`).

## [1.3.5] - 2026-12-01
- Codex: installable via marketplace (#21, thanks @GamerDubz).
- `run_in_blender`: undoes Git Bash path rewriting; `MSYS_NO_PATHCONV` and `cygpath` no longer needed (#20, thanks @sabotdrill).

## [1.3.4] - 2026-11-27
- `review_shots`: no longer crashes on Blender 4.2 with `'ImageFormatSettings' object has no attribute 'media_type'` (#16, thanks @1915rising).

## [1.3.3] - 2026-11-21
- `bind_mesh`: rigs a few mm or km tall (unit-mismatched imports) got rigid single-bone weights; now bound at human size and restored.
- `export_asset`: static props no longer get an empty animation take in FBX.
- `qa_check`: mirrored (negative-scale) objects no longer reported inside out; meshes with no faces are flagged.
- `apply_stack --apply`: works on multi-user meshes; skips (instead of crashing) meshes with shape keys.
- `auto_retopo`: decimate/planar no longer crash on meshes with shape keys (dropped on the low copy).
- `toon_setup --remove`: no leftover empty material slot.
- Clearer errors: `turntable` with nothing to frame, `shapekeys` missing key, `stress_poses` with no recognised bones.

## [1.3.2] - 2026-11-17
- `rig_check`: no longer crashes with `slice steps not supported` on skinned meshes with 4000+ vertices (#11, thanks @JairAgu).

## [1.3.1] - 2026-11-14
- Fixes from end-to-end prop and rigged-character runs (#8, thanks @Sebiria): `loop_check` no longer flags smooth reversals as hitches (now reports `kink`/`dip`), glTF export drops other rigs' actions, `rig_check` ignores muted constraints and maps Rigify bones to Unity Humanoid correctly, PBR presets set the viewport color, Git Bash path note.
- Retopo: Quadriflow voxel-remeshes first again (≈4x faster on dense meshes) and retries on the source mesh only if that fails.
- `review_shots`: 1–3 views fit on one row; unused grid cells use the background instead of white.
- `uv_pack`: warns when `seams`/`min_stretch` runs on a mesh with no seams.

## [1.3.0] - 2026-11-13
- Blender 5.3 support (5.2 LTS still works). All 69 tests pass on 5.3.0; CI tests both 5.2.3 and 5.3.0.
- Core: 5.3 migration table (compositor effects stack, glTF compressed-image options, VSE `RIPPLE`, LoopTools ops, Gaussian-splat point clouds, rotation-mode conversion).
- Export: KTX2 textures from Blender via the `web` preset (`--set export_compressed_images_type=KTX2`), plus the new glTF options and collection centers.
- Notes for 5.3 in rendering, time of day (sky table re-checked, sun disc now emits light), geometry nodes, rigging, modeling, retopo, video, animation, PBR, add-ons and pipeline.

## [1.2.0] - 2026-10-30
- New skills: `blender-texturing` (wear/grime/dust, decals), `blender-stylized-npr` (toon shading, outlines), `blender-hair-grooming` (hair, fur, hair cards), `blender-environment-kits` (terrain, scatter, modular kits), `blender-clothing` (garments, no clipping), `blender-video-editing` (VSE edits, camera tracking).
- Animation: mocap retargeting with auto bone maps (`retarget.py`), loop pop/hitch checker (`loop_check.py`).
- Asset QA: catches faces on empty material slots, missing textures, and data maps set to sRGB.
- Sculpting: proportions, hard-surface and bake-source reference.
- Fix: re-running `surface_weather.py` no longer disconnects the weather layer.
- Validator flags script names that don't exist. Verified on Blender 5.2.3.

## [1.1.0] - 2026-10-16
- New `blender-time-of-day`: sky + sun measured from Blender's sky model, night with moon/stars, fog from visibility, moods (cyberpunk, horror, underwater, desert).
- New `blender-weather-fx`: looping rain/snow/dust/embers, wet surfaces, puddles with ripples, snow cover, lightning.
- With vs without skills comparison page, README banner and icon.

## [0.1.0] - 2026-10-14
- 20 Blender 5.2 skills for AI agents (Claude Code, Codex, OpenCode, Gemini CLI, Copilot, Cursor).
- 26 tested scripts (MCP + headless): QA, baking, UV/texel density, retopo, LODs, export presets, Rigify, skinning, animation bake, GN builder, render, lookdev, simulation, batch.
- Installers for every agent, Claude Code plugin/marketplace, validator, headless test suite, CI.
