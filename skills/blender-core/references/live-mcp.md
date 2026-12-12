# Blender Lab MCP transport

The host runner prefers the official **Blender Lab MCP** add-on and falls back to a headless Blender CLI. This page records the transport details behind that behavior. For normal work, use [run_in_blender.py](../scripts/run_in_blender.py); it selects the backend automatically.

## Requirements

- Blender **5.2 LTS or newer** (5.3.1 recommended for 5.3).
- The **MCP** extension by Blender Lab, installed from `projects.blender.org/lab/blender_mcp`. Add-on module id: `bl_ext.lab_blender_org.mcp`. Server package: `blender-mcp` / `blmcp`.
- The extension enabled with server autostart on, or the server started manually:

```python
import bpy
bpy.ops.blmcp.server_start()
```

- Default endpoint `localhost:9876`. Override with `BLENDER_MCP_HOST`, `BLENDER_MCP_PORT` and `BLENDER_MCP_TIMEOUT` (seconds, default 300).

The headless fallback is unchanged: it finds Blender through `BLENDER_EXE`, `PATH` or standard install directories. Its process deadline is `BLENDER_TIMEOUT` (seconds, default 300; `0` disables it). The host test and smoke commands use `BAS_TEST_TIMEOUT` (default 1800) and `BAS_SMOKE_TIMEOUT` (default 900).

## Wire protocol

The runner speaks the socket protocol directly; no MCP client package is needed on the host.

- Request: a UTF-8 JSON object terminated by a null byte.

```text
{"type":"execute","code":"<python source>","strict_json":true}\0
```

- The add-on executes `code` in a fresh namespace pre-seeded with `{"result": {}}`. The code must assign a **dict** to `result`.
- Success: `{"status":"ok","result":{...}}`, plus optional `stdout`/`stderr`.
- Error: `{"status":"error","message":"<traceback>"}`.
- The response is null-byte-delimited JSON. The server closes the connection after responding.
- Limits: requests up to 10 MiB; large responses are drained incrementally by Blender's timer, so the client read timeout must be generous. Abandoned clients are evicted after roughly 10 seconds.
- Deferred execution (`check_is_finished`) is only supported by the interactive add-on server and is rejected in background mode. These skills send synchronous code only.

`strict_json: true` makes a non-JSON-serializable `result` an error. Skill results are already JSON-shaped, so this catches bugs early.

## How a tool call runs

The runner does not reimplement argument parsing on the host. It sends code that:

1. Imports the target script's sibling `_bpyx` helper and temporarily replaces `_bpyx.emit` with a recorder.
2. Sets `sys.argv` to the script plus its arguments after `--`.
3. Executes the script with `runpy.run_path(..., run_name="__main__")`, which builds the real parser and calls `_bpyx.cli(run, p)`.
4. Returns the last recorded result. Earlier records are preserved in `records` for progress-style tools.

This keeps options, defaults, `--help` JSON output and error wrapping identical on both backends, with one deliberate exception: `--save`.

`--save` has a different scope on each backend. On the live path it is a **runner-level checkpoint**: the payload strips it before invoking `_bpyx.cli` and then calls the shared `_bpyx.save_blend(..., copy=True)`, so any runnable tool accepts it even if its own parser has no `--save` option. The live scene keeps its current filepath. On the CLI path `--save` remains tool opt-in: only tools that define the option accept it, and a save adopts the new filepath inside that disposable process. Both paths use the same `_bpyx.save_blend` implementation.

## Fallback matrix

| Request | Backend |
|---|---|
| `--list`, `--which`, `--expr`, `--empty`, `--user-prefs` | local / CLI |
| `batch_process`, `check_export` | CLI always (they replace the open file) |
| `track_camera` | live only (needs a Clip Editor) |
| `--blend FILE` and live filepath resolves to the same file | MCP |
| `--blend FILE` and live filepath differs or is unsaved | CLI |
| no `--blend`, handshake succeeds | MCP |
| MCP refused, timed out or invalid before execution | CLI, with `fallback` reason |
| tool failed after MCP accepted the request | report failure, no CLI retry |

`--live` turns a missing or unusable live session into exit 2. `--cli` never opens the socket. Auto mode is the default and adds `backend` (`mcp` or `cli`) to the final JSON. MCP results also include `live_file`.

`track_camera` is not listed by `--list` because it cannot run headless. Call it by positional script path in a live session:

```bash
python skills/blender-core/scripts/run_in_blender.py --live \
  skills/blender-video-editing/scripts/track_camera.py -- --clip shot.mp4 --focal 35 --sensor 36
```

`--cli` is rejected for it, and `-- --help` still returns the parser JSON through the live runner.

Safety rules:

- Never call `bpy.ops.wm.read_factory_settings`, `open_mainfile` or another scene reset through the live path.
- One tool call is one request and one execution. A failure after acceptance is never retried on the other backend, because that could apply edits twice.
- Live `--save` is a checkpoint copy, not a re-path of the user's session.

## Verified environment

The behavior above was verified against:

- Blender **5.3.0**.
- Add-on `bl_ext.lab_blender_org.mcp` **v1.0.3**, enabled and autostarting.
- Installed at `/home/marty/.config/blender/5.3/extensions/lab_blender_org/mcp/`.
- TCP server on `localhost:9876`; operators `bpy.ops.blmcp.server_start` / `server_stop`.

The add-on is detected by the `blmcp` operator namespace, not by the extension module id, because extension-repo and zip installs can use different ids. Blender older than 5.2 is rejected.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `cannot connect ... Connection refused` | Blender is closed, the extension is disabled, or the server is stopped. Start Blender and enable MCP, or run `bpy.ops.blmcp.server_start`. Auto mode falls back to CLI. |
| `connected Blender has no Blender Lab MCP add-on` | The socket is served by something else, or the add-on is missing. Check the MCP extension is installed and enabled. |
| `too old for these skills` | Upgrade to Blender 5.2 LTS or newer. |
| Handshake or response times out | A large response can take longer than a small probe; raise `BLENDER_MCP_TIMEOUT`. For a hung client, restart the server. |
| Port occupied by a non-MCP service | Change `BLENDER_MCP_PORT` (and the add-on preference) or stop the other service. |
| WSL host with a Windows Blender | Same-file detection and known path flags are converted with `wslpath`. Raw JSON values and nested paths still need Windows-visible paths. |
| `--blend` fell back to CLI unexpectedly | The live scene is a different file or unsaved. Open the requested file in the live session, or use `--cli` deliberately. |
| Batch or export tool refuses to run live | `batch_process` and `check_export` replace the open file; they are fixed to the headless path. |
| Result is not JSON-serializable | `strict_json` rejects it. Return plain dicts/lists/strings/numbers, not Blender datablocks. |
