<p align="center"><img src="assets/banner.png" width="420" alt="Blender Agent Skills"></p>

<p align="center"><strong>Blender Agent Skills v2plus · 34 skills · 54 headless tools</strong><br>Blender workflows for Codex, Claude Code, OpenCode, Gemini CLI, Copilot, and Cursor.</p>

Give an agent a Blender scene and a measurable goal. It can inspect the scene, change a working copy, render evidence and check what survived export. Start with [blender-core](skills/blender-core/SKILL.md) and load the specialist for the next step.

**Blender 5.2 LTS and 5.3** are supported. Native Gaussian splats require 5.3. On 5.3, prefer 5.3.1 and review [what changed in the patch](skills/blender-core/references/api-changes-5x.md#blender-531), especially if a Geometry Nodes graph samples a color image.

Work on a saved file in the background with Python 3.9+ and Blender, or in a live scene through the official **Blender Lab MCP** add-on. The runner prefers MCP, falls back to a headless CLI automatically, and needs no external Python packages.

## MCP-first runner

When a live Blender answers the MCP socket, the runner sends the tool there, so unsaved edits are visible. When it does not, the same command runs in a headless Blender process. Use `--live` to require the open session (exit 2 instead of falling back) and `--cli` for reproducible or CI runs. The final JSON reports `backend` as `mcp` or `cli`, plus a `fallback` reason when the live probe failed.

Install the MCP extension by Blender Lab from `projects.blender.org/lab/blender_mcp`, enable it, and leave the server on `localhost:9876`. Set `BLENDER_MCP_HOST`, `BLENDER_MCP_PORT` and `BLENDER_MCP_TIMEOUT` to change the endpoint. `batch_process` and `check_export` always stay headless because they replace the open file; `track_camera` always needs the live Clip Editor.

## What's new in v2plus

v2plus is this fork's release line, diverging from upstream 2.0.0. Changes since the fork:

- **Blender Lab MCP-first runner** — tools run inside a live Blender session and fall back to a headless CLI automatically; `--live` requires MCP and `--cli` forces a reproducible process.
- **MPFB body creation and [reference fidelity](skills/blender-reference-fidelity/SKILL.md) split** — `blender-mpfb-character` covers generation, tuning and measurement (`env_check`, `generate_human`, `targets`, `measure_human`); `blender-reference-fidelity` adds generic reference probing, orthographic comparison renders, silhouette/profile/palette metrics, paired contact sheets and a completion gate (`reference_probe`, `render_compare`, `compare_silhouette`, `sample_palette`, `fidelity_gate`).
- **Faster, leaner checks** — asset QA keeps geometry in NumPy arrays (peak RSS 1.28 GB → 0.92 GB on a 300k-triangle mesh), UV overlap on a stacked 90k-face layout drops 1.16 s → 0.08 s, texel density is 6.1x faster, UV collapse 4.4x and the weather mask 4.9x on 180k–251k element meshes.
- **Checkout-only install** — the Node.js installer and npm packaging are gone; use the Bash or PowerShell installer from a clone.

| Ask your agent to… | Skill | Evidence to expect |
|---|---|---|
| Generate and measure an MPFB human body | [MPFB character](skills/blender-mpfb-character/SKILL.md) | Seeded body, macro/detail targets, body measurements, ratios and region boxes |
| Match any assembled asset to reference photos and gate completion | [Reference fidelity](skills/blender-reference-fidelity/SKILL.md) | Reference spec, orthographic shaded/clay/silhouette panels, IoU/profile/palette metrics, manifest evidence and `fidelity_gate` |
| Run a check inside an open scene | [Core](skills/blender-core/SKILL.md) | `backend: mcp` with no re-path, or a CLI fallback reason |

Agents can discover installed commands with `--list`, query their JSON argument schemas and enforce checks with `--require-pass`. The [extension checker](skills/blender-addon-development/SKILL.md) also tests packaged add-ons through two registration cycles when requested.

**Upgrading from 1.x** — update the core and specialist skills together. Positional script paths still work. Pass explicit names after `--objects` and give `--save` a `.blend` filename. Automation should handle a nonzero exit for missing results, failed scripts and rejected checks. Older generated objects without ownership records may need a new output name. See the [changelog](CHANGELOG.md) for migration details.

## Install

Choose one method per project. Check the installed version before using the current commands.

**From a checkout**

```bash
git clone https://github.com/lordhaedn/blender-skills
cd blender-skills
./install/install.sh --agent codex --project .
```

On Windows run `.\install\install.ps1 -Agent codex -Project .` from the checkout. The shell installer supports `--agent`, `--project`, `--skills` and `--uninstall`. PowerShell equivalents are `-Agent`, `-Project`, `-Skills` and `-Uninstall`.

## Run a first check

Run these commands from the repository root. For a project installation, replace `skills/` with `.agents/skills/` or `.claude/skills/`. Set `BLENDER_EXE` to select a specific Blender binary.

```bash
python skills/blender-core/scripts/run_in_blender.py --list
python skills/blender-core/scripts/run_in_blender.py --which
python skills/blender-core/scripts/run_in_blender.py --tool env_report -- --limit 5
python skills/blender-core/scripts/run_in_blender.py --live --tool qa_check -- --objects Chair
python skills/blender-core/scripts/run_in_blender.py --cli --tool qa_check --require-pass -- --objects Cube
```

The last command checks the factory cube without editing a project. `--cli` keeps the run reproducible even when a live session is open; `--live` requires MCP and exits 2 when it is unavailable. Use `--empty` for a new scene without startup objects or `--blend input.blend` for a saved scene. In CLI mode each invocation starts a new process. Pass `--save` to an editing tool and use the returned `saved` path for the next step; a live `--save` writes a checkpoint copy without re-pathing the open scene.

The runner accepts its flags before `--`. After the separator, `--help` prints the tool's actual JSON argument schema. Read both the process status and the result.

| Exit | Meaning |
|---|---|
| 0 | The command ran. Read `pass` for checks without `--require-pass`. |
| 1 | The script or Blender failed, or a required result was missing. |
| 2 | The runner could not resolve the request or start Blender. |
| 3 | `--require-pass` was set and the final record did not have `pass=true`. |

## Check an animated delivery

Suppose `character.blend` contains a mesh called `Body` and the matching GLB has one clip spanning frames 1–25. Start on a matching pose and keep vertex order stable within each scene.

```bash
python skills/blender-core/scripts/run_in_blender.py --blend character.blend --tool check_export --require-pass -- --file //character.glb --source-objects Body --require skin animation --frames 1-25 --track-vertices --position-tol 0.0001
```

In a test scene, swapping joint assignments passed a rest-pose check. Sampling the motion caught the error on **23 of 25 frames**. Read `positions.worst_frame` and `positions.max_error_m` to decide which pose to inspect. For coincident source vertices, see [how the two comparison modes differ](skills/blender-interchange-qa/SKILL.md#compare-motion).

## Try a complete task

> Frame the animated radio for a portrait ad. Reserve the top quarter for a headline. Keep the existing grade and show the tightest frames.

Use [camera framing](skills/blender-camera-framing/SKILL.md) to check every frame, [compositing](skills/blender-compositing/SKILL.md) to inspect existing effects and [rendering](skills/blender-rendering/SKILL.md) for proof images.

> The character looks fine at rest but bends incorrectly after GLB export. Compare the source and delivery across the full clip.

Use [interchange QA](skills/blender-interchange-qa/SKILL.md) to check the imported take, compare vertex trajectories and report the worst frame. Test the final asset in its destination engine separately.

## Skills

| Skill | When to use it |
|---|---|
| [`blender-core`](skills/blender-core/SKILL.md) | Discover tools, inspect the current build and route a task |
| [`blender-scene-setup`](skills/blender-scene-setup/SKILL.md) | Audit transforms, units, collections, links and libraries |
| [`blender-hardsurface-modeling`](skills/blender-hardsurface-modeling/SKILL.md) | Choose a bevel, boolean and normals stack for mechanical forms |
| [`blender-sculpting`](skills/blender-sculpting/SKILL.md) | Shape organic forms and manage multiresolution detail |
| [`blender-retopology-uv`](skills/blender-retopology-uv/SKILL.md) | Retopologize, unwrap, pack and measure texel density |
| [`blender-pbr-materials`](skills/blender-pbr-materials/SKILL.md) | Build Principled materials from texture sets and measured values |
| [`blender-texturing`](skills/blender-texturing/SKILL.md) | Add wear, grime, rust and conforming decals |
| [`blender-texture-baking`](skills/blender-texture-baking/SKILL.md) | Bake normals, AO, curvature, IDs and packed maps |
| [`blender-geometry-nodes`](skills/blender-geometry-nodes/SKILL.md) | Build and inspect procedural modifiers from JSON |
| [`blender-gaussian-splats`](skills/blender-gaussian-splats/SKILL.md) | Inspect PLY or SPZ scans and filter a copy with native 5.3 splats |
| [`blender-mpfb-character`](skills/blender-mpfb-character/SKILL.md) | Generate, tune and measure MPFB human bodies and region boxes |
| [`blender-reference-fidelity`](skills/blender-reference-fidelity/SKILL.md) | Probe references, compare assembled silhouettes and palettes, and gate fidelity |
| [`blender-character-rigging`](skills/blender-character-rigging/SKILL.md) | Build Rigify rigs, bind meshes and test joint deformation |
| [`blender-facial-shapekeys`](skills/blender-facial-shapekeys/SKILL.md) | Check actual deformation of expressions, visemes and corrective keys |
| [`blender-animation`](skills/blender-animation/SKILL.md) | Retarget motion, bake actions and test loop boundaries |
| [`blender-clothing`](skills/blender-clothing/SKILL.md) | Fit clothing, transfer weights and check penetration across poses |
| [`blender-hair-grooming`](skills/blender-hair-grooming/SKILL.md) | Groom hair and fur or prepare cards for a game |
| [`blender-game-optimization`](skills/blender-game-optimization/SKILL.md) | Measure geometry and texture budgets, build and compare LODs |
| [`blender-export-pipelines`](skills/blender-export-pipelines/SKILL.md) | Choose FBX, glTF or USD settings for game engines, web and AR |
| [`blender-interchange-qa`](skills/blender-interchange-qa/SKILL.md) | Re-import the delivery and compare dimensions, morphs and animated vertices |
| [`blender-camera-framing`](skills/blender-camera-framing/SKILL.md) | Fit or audit a camera over multiple frames with asymmetric safe areas |
| [`blender-lighting-lookdev`](skills/blender-lighting-lookdev/SKILL.md) | Light a product, build an HDRI setup or make a turntable |
| [`blender-rendering`](skills/blender-rendering/SKILL.md) | Render stills and sequences with EEVEE, Cycles or Workbench |
| [`blender-compositing`](skills/blender-compositing/SKILL.md) | Inspect the effect stack, composite a plate and add a removable grade |
| [`blender-stylized-npr`](skills/blender-stylized-npr/SKILL.md) | Create cel bands, contours, ink and Grease Pencil Line Art |
| [`blender-environment-kits`](skills/blender-environment-kits/SKILL.md) | Generate terrain, scatter prototypes and test modular seams |
| [`blender-time-of-day`](skills/blender-time-of-day/SKILL.md) | Balance sky, sunlight, moonlight and volumetric fog |
| [`blender-weather-fx`](skills/blender-weather-fx/SKILL.md) | Layer precipitation, wetness, snow cover and lightning |
| [`blender-simulation`](skills/blender-simulation/SKILL.md) | Prepare rigid bodies, cloth, fluids and caches |
| [`blender-video-editing`](skills/blender-video-editing/SKILL.md) | Sequence clips and sound, or solve camera motion in a live Clip Editor |
| [`blender-addon-development`](skills/blender-addon-development/SKILL.md) | Build an extension and check registration and teardown |
| [`blender-pipeline-automation`](skills/blender-pipeline-automation/SKILL.md) | Convert or audit a folder with per-file JSON results |
| [`blender-asset-qa`](skills/blender-asset-qa/SKILL.md) | Check topology, UVs, weights, missing textures and multi-angle previews |
| [`blender-workflow-recipes`](skills/blender-workflow-recipes/SKILL.md) | Plan complete assets and shots with checks between stages |

## Development

Edit the shared helper in `shared/_bpyx.py` and run `python tools/sync_shared.py` after changes. See [AGENTS.md](AGENTS.md) for the execution contract and test guidance.

```bash
python tools/sync_shared.py --check
python tools/validate_skills.py --strict
python tools/trigger_check.py
python -m unittest discover -s tests/unit
python tools/run_tests.py
python tools/smoke_agent.py

uvx ruff@0.17.7 check .
uvx ty@1.4.0 check tools tests/unit skills/blender-core/scripts/run_in_blender.py skills/blender-core/scripts/mcp_live.py
uvx ty@1.4.0 check .
```

The routing test is a lexical regression check. The Blender suite executes real scenes and validates CLI examples against both argument parsers. The smoke test installs the skills into a temporary project and checks a saved scene, a rendered PNG and a re-imported GLB. Set `BAS_SKIP_GPU=1` on headless machines without a graphics context; it only affects background `-b` runs. `python tools/run_tests.py --live` runs the live-bridge and GPU-only tests against an open Blender Lab MCP session. The GPU live suite resets the scene, so it runs only when the session is empty, unsaved and non-dirty with one scene, or when `BAS_LIVE_RESET=1` writes a checkpoint `.blend` first.

`uvx` tools are verification-only, not runtime dependencies. The strict host `ty` command must pass on its own; the whole-project `ty` run uses `.github/ty-baseline.json`, a regression gate for untyped Blender APIs rather than a claim that those scripts are fully typed. Refresh it deliberately with `uvx ty@1.4.0 check --update-baseline .` after an intended refactor.

`qa_check` rasterizes at most `--uv-sample` faces when estimating UV overlap (10000 by default, `0` samples every face). It stores geometry in NumPy arrays and triangulates the bmesh in place, so large meshes use much less Python heap; peak RSS still includes the working bmesh and BVH. CLI deadlines are configurable: `BLENDER_TIMEOUT` (seconds, default 300, `0` disables it), `BAS_TEST_TIMEOUT` (default 1800) and `BAS_SMOKE_TIMEOUT` (default 900).

## Original Credits

Free and open source. Forked from https://github.com/EL4CTEO/blender-skills

MIT License
