# CLI contract

The CLI is the stable authoring front door; rendering and compilation are
provided by a separately installed SDK backend. This keeps project creation and
automation usable while unavailable capabilities fail honestly.

## Project lock

Every command except `create`, `doctor`, `--help`, and `--version` searches from
the requested path or current directory toward the filesystem root for
`framework.lock`. Version 1 pins:

- schema `vellum.project-lock.v1`;
- a deterministic 24-character project identity;
- the exact framework version and installed artifact identity (verification
  state, SHA-256, target, and source commit), plus a separately versioned CLI
  protocol API;
- the exact `@vellum/ui` package identity, which must agree with the committed
  npm lock;
- the source template and template version.

An unsupported schema, malformed identity, CLI API mismatch, or installed SDK
artifact mismatch fails before a backend is invoked. The framework pin is
passed to the backend, which must use
the matching SDK. Separating CLI API compatibility from the framework pin lets
the CLI gain backward-compatible fixes without making every existing project
unopenable. The lock is tool-owned and should be committed. `app.toml`,
`package.json`, and `package-lock.json` are developer-owned within their
validated roles. Projects
made from a local source install are explicitly marked unverified with no SHA
or commit; verified installs pin the archive SHA exactly.

## Create templates

`vellum create` exposes three product shapes. They share one canonical project
base and differ only where the application genuinely differs:

- `--template blank` is the default and contains the smallest interactive
  TypeScript application and finite smoke scenario;
- `--template imported-app` requires `--from figma FILE` or
  `--from design-ir FILE`; omitting `--template` while using `--from` selects
  it automatically;
- `--template cpp-component` adds one app-owned component ABI source,
  declaration, JSX use, fallback, and mutation scenario.

`basic` remains an explicit compatibility alias for projects and automation
created before these names were public. A source cannot be combined with
`blank` or `cpp-component`; this fails before the destination is written.
Successful create JSON reports both the effective `template` and nullable
`template_requested` fields under `data`.

## JSON result

`--json` emits exactly one compact object:

```json
{
  "schema": "vellum.cli.result.v1",
  "cli_version": "0.2.12",
  "command": "build",
  "ok": false,
  "status": "capability_unavailable",
  "message": "The installed SDK does not provide 'build' for target 'macos'.",
  "data": {},
  "diagnostics": []
}
```

Fields are always present. Scripts should branch on `ok` and `status`, not
human prose. Exit codes are: `0` success, `2` usage, `3` project/lock error, `4`
unavailable capability, and `5` backend/protocol failure.

For `--json design-debug`, the CLI captures the native runner's output in
`data.stdout` and `data.stderr`, and records its exit code in `data.exit_code`.
A successful runner returns status `ok` and exit 0; a failed runner returns
`backend_failed` and exit 5. A launch error returns `backend_execution_error`
and exit 5. Without `--json`, the runner's streams and exit code pass through.
Discovery uses `VELLUM_DESIGN_DEBUG`, then `$VELLUM_SDK_ROOT/bin/vellum-design-debug`;
a missing or non-executable runner returns `capability_unavailable` and exit 4.

`diagnose-gpu` runs the GPU adapter probe, discovered from `--probe`, then
`VELLUM_GPU_ADAPTER_PROBE`, then `$VELLUM_SDK_ROOT/sdk/bin/vellum-gpu-adapter-probe`, which
every macOS and Linux SDK ships.
The probe must print one `pulp.gpu-adapter-probe.v1` JSON line whose verdict
agrees with its exit code (0 pass, 1 fail, 2 unavailable); a missing field, a
wrong type or a disagreement is `invalid_probe_output` (exit 5). A `pass` is
accepted only when its evidence names an adapter, renderer and backend, is not a
software fallback, and matched every swatch. `fail` returns `gpu_probe_failed`
(exit 5) with the reason in `data.reason` and `diagnostics`; `unavailable`
returns `capability_unavailable` (exit 4). `--simulate-empty-adapter` is the
negative control and must always fail: a probe that still passes with an
adapter name is reported as `negative-control-ignored`. Timeouts must be finite
and positive, and `screenshot --dump-tree` may not name the `--output` file.

`screenshot --bundle B --output P.png [--scale 1|2] [--dump-tree F]` renders a
bundle offscreen through `vellum-app-host` (`$VELLUM_APP_HOST`, then
`$VELLUM_SDK_ROOT/sdk/bin/vellum-app-host`), always with `--no-window`. The host
writes into scratch and the CLI copies a decoded, valid PNG to `--output`, so a
stale file never counts. Result data carries `output`, `bytes`, `width`,
`height`, `scale` and `sha256`. A bad bundle, extension, scale or timeout is
`invalid_arguments` (exit 2) before the host runs; no host is
`capability_unavailable` (exit 4); a host failure or no valid PNG is
`capture_failed` (exit 5).

## Backend protocol

The CLI discovers an executable in this order:

1. `VELLUM_BACKEND`;
2. `$VELLUM_SDK_ROOT/bin/vellum-backend`;
3. `vellum-backend` on `PATH`.

An SDK archive that was unpacked but never installed has neither an install
manifest nor `bin/`. Its own CLI then runs the dispatcher beside it instead of
step 2, whether or not `VELLUM_SDK_ROOT` names that archive, and new projects
record an unverified SDK identity. A project whose lock pins a verified artifact
is refused there with `sdk_artifact_mismatch`, because an unpacked archive has no
artifact identity to compare. An installed SDK that lost its manifest or its
launchers, but not both, is refused.

It invokes:

```text
vellum-backend COMMAND --project ABSOLUTE_ROOT --json \
  --framework-version EXACT_VERSION --cli-api API [command options]
```

The framework/API arguments are a required compatibility handshake. The
installed dispatcher checks them against `metadata.json`, then routes
`import`/`reimport` to `vellum-import-backend` and reserves
`vellum-native-backend` for native application commands. Those executables never
replace one another.

The selected backend must write one JSON object with `ok`, `status`, `message`, optional
`data`, and optional `diagnostics`; it must use a nonzero exit status on
failure. The front end nests that response under `data.backend`, preserving the
stable outer schema.

## Command availability

| Command | CLI-only today | Backend capability |
|---|---:|---|
| `create [--template blank|imported-app|cpp-component] [--no-verify] [--run]` | yes | with a native SDK, builds and tests by default; `--run` launches |
| `doctor [--fix]` | yes | reports backend availability |
| `dev --target macos|web` | yes (supervisor) | watches, builds, and drives a target reload adapter; see [Development loop](dev.md) |
| `import` / `reimport` | no | implemented by the installed `@vellum/design-ir` backend |
| `design check` / `design diff` | no | deterministically regenerate the active source and authored overlay without writing; `check` fails on generated drift and `diff` reports it |
| `design md-lint` / `md-diff` / `compile` / `lint-adherence` / `record` / `gallery` / `handoff` / `variants` / `tweak` / `export-tokens` / `scene` | no | run in the installed `vellum-design-tool` (or `$VELLUM_DESIGN_TOOL`) with their arguments unchanged, and print the tool's own output. Native `--json` flags retain their verb-specific meaning. Global `vellum --json design <verb>` wraps stdout, stderr, and exit code in `data` without changing native arguments or artifact selection. A missing tool reports `capability_unavailable` (exit 4). `gallery` inventories cards with `--no-render` or `--json`; card rendering is not available yet. `scene` draws a DesignIR document to a PNG on the CPU, at another size with `--width` and `--height`, and lists on stderr, or with its `--json` on stdout, what the picture does not carry as authored; a document it cannot draw exits 1 and writes no file |
| `design-debug --prompt TEXT --script FILE [--response-file FILE]` | no | macOS: runs the installed `vellum-design-debug` (or `$VELLUM_DESIGN_DEBUG`) with its arguments unchanged. It loads the design-chat script into a headless widget bridge, applies a recorded response (or runs the `--ai-cli` / `VELLUM_AI_CLI` template), and writes before/after/diff PNGs plus `latest-report.json`. A missing runner reports `capability_unavailable` (exit 4). |
| `diagnose-gpu [--probe PATH] [--simulate-empty-adapter]` | yes | macOS: runs the GPU adapter probe and fails unless the adapter, renderer and rendered swatches check out. See above. |
| `screenshot --bundle B --output P.png [--scale 1\|2] [--dump-tree F]` | yes | macOS: offscreen render through the installed `vellum-app-host`, no window. See above. |
| `build` / `run` | no | macOS builds/launches a real `.app`; web builds a static app and reports its local serve command; finite headless runs are available |
| `test` | no | macOS executes bounded native scenarios; web executes the shared scenario contract in Chrome |
| `capture` | no | macOS captures PNGs and composes bounded capture matrices/montages; web runs a bounded interaction plan in Chrome and writes the settled page as a PNG |
| `package` | no | macOS creates an ad-hoc-signed `.app`; web creates a reproducible static `.tar.gz` |

Installed SDK metadata carries a boolean capability for every backend command.
The CLI rejects a false capability before dispatch, so the existence of the
import backend never implies that native build, run, capture, or packaging is
available.

Each target backend response uses the exact `vellum.backend.result.v1` schema.
The macOS backend reads only the installed host, libraries, UI bundler, and
application project. The web backend reads only the installed web payload,
runtime, UI bundler, and application project. Unsupported targets, commands,
and missing payloads are errors, never successful no-ops.

`[capabilities].persistence` accepts only `"none"` or the explicit
`"state-v1"` whole-runtime snapshot lane. The macOS package records that exact
choice in its Info.plist; the host does not infer persistence from use of
`useState` or `createApp`.

An application may declare app-owned custom C++ paint components through the
versioned manifest and ABI described in
[`custom-components.md`](custom-components.md). They are compiled into the app,
not into the installed SDK, and cannot include Vellum renderer internals.

`doctor --fix` creates safe project-local cache/state directories and projects
the exact locked UI package from the installed SDK into ignored `.vellum/`
state. It does not silently install system packages or modify shell profiles.
