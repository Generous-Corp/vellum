# Vellum application projects

How a project made by `vellum create` is laid out, and the commands that work
on it. Every command accepts `--json` before or after the command name and
prints one `vellum.cli.result.v1` object; see [the CLI contract](cli/contract.md).

## Commands

| Command | Purpose |
| --- | --- |
| `vellum create` | Scaffold `blank`, `imported-app`, or `cpp-component` and validate the exact-pinned project |
| `vellum doctor` | Inspect requirements and repair safe project-local state |
| `vellum import`, `vellum reimport` | Materialize or update a supported immutable design source |
| `vellum build`, `vellum run`, `vellum dev` | Build, launch, or watch a declared target |
| `vellum test`, `vellum capture` | Run finite scenarios and keep visual evidence |
| `vellum package` | Produce the target's current package format |

A typical session. Supply your own design exports as
`revision-a.source.json` and `revision-b.source.json` for import and reimport.

```sh
vellum create MyApp
cd myapp
vellum doctor --fix
vellum import ./revision-a.source.json --source-type figma --as main
vellum reimport --source ./revision-b.source.json --as main
vellum build --target macos
vellum run --target macos
vellum test
vellum capture --scenario smoke --output artifacts/smoke.png
vellum capture --matrix tests/capture-matrix.json --montage --output artifacts/montage.png
vellum package --target macos --output dist
```

`vellum dev --target macos` watches the project, rebuilds and reloads until
you stop it, so run it in its own terminal. See [Development loop](cli/dev.md).

With a runnable target in the installed SDK, `vellum create` scaffolds, builds,
and runs a finite smoke scenario. It uses macOS when both macOS and web are
available. Pass `--run` to launch after validation. Without a runnable target,
plain `vellum create` scaffolds the project and reports validation as unavailable.
The macOS host must report Skia Graphite over Dawn on Metal, semantic interaction
routing, and non-blank output without fallback. The macOS package is an
ad-hoc-signed `.app`.

To start from a Pulp Figma-plugin export:

```sh
vellum create "Imported App" --from figma /absolute/path/to/frame.pulp.zip --run
```

This uses the source key `main` unless `--as` names another. The installed CLI
unpacks the `.pulp.zip` itself and keeps the original bytes as immutable source
evidence. The accepted source formats are listed in
[Import and reimport](cli/import-reimport.md).

`vellum doctor` reports requirements as versioned JSON. `vellum doctor --fix`
repairs project-local SDK material that can be changed safely and gives one
instruction for OS-owned or licensed prerequisites.

Backends are found through `VELLUM_SDK_ROOT`, `VELLUM_BACKEND`, or `PATH`.
Native macOS application commands require the pinned renderer and the native
app payload. The installed `metadata.json` lists commands per target under
`capabilities.targets`. A complete WebAssembly payload supports
`--target web` without the native renderer. `build` and `package` produce a
static site. `test` requires Chrome. `run` gives local serving instructions
and `--json` includes the serve command. Web capture requires a capture
backend and a compatible browser. Import and reimport depend on the
installed design import backend.

## Layout

`app.toml` is the developer-owned source of app identity, entry point, targets,
capabilities, and packaging. `framework.lock` pins one exact SDK artifact and
JS package identity, so a different SDK with the same version number is
rejected before any backend runs. `package-lock.json` is an exact npm lock: the
installed SDK checks its shape, copies the immutable `@vellum/ui` runtime into
the ignored `.vellum/packages/`, and does this without network npm access.

| Path | Owner | Contents |
| --- | --- | --- |
| `sources/imported/` | tool | Immutable design snapshots |
| normalized DesignIR, generated UI, tokens, assets, reports | tool | Inspectable, regenerated on reimport |
| `src/` | developer | TypeScript and JavaScript |
| `native/` | developer | Optional application C++ |
| `tests/` | developer | Scenarios and capture matrices |

Generated projects commit `.vellum/agent-instructions.md` and `AGENTS.md` so
coding agents keep the same generated-versus-authored boundary. Agents should
follow the [application-authoring skill](../.agents/skills/vellum-app-authoring/SKILL.md);
`python3 tools/agent_instructions/verify.py --json` checks its manifest against
the real CLI parser, so it cannot name a command, flag or import route the CLI
does not support. Installed SDKs carry the same skill under
`$VELLUM_SDK_ROOT/.agents/skills/vellum-app-authoring/`.

## Text input and persistence

On macOS, `TextInput` supports pointer focus, direct key and text input, caret
and selection, IME composition, accessibility text, and scripted `input` and
`key` scenario steps. `persistence = "state-v1"` in the `[capabilities]` table of `app.toml` saves and
restores a whole-app snapshot. There is no clipboard editing, general storage
API, state migration, sync, or mobile text input yet. Details are in
[`@vellum/ui`](../packages/vellum-ui/README.md) and
[Interaction capture and montages](cli/capture.md).

## SDK compatibility

A project pins the SDK version, source commit, target and checksum in
`framework.lock`. Compatibility applies to that exact pin. C++ ABI, schemas
and CLI names can change across releases.

Scripted UIs use TypeScript, JavaScript or JSX. The
[web-compat SDK](web-compat-sdk.md) provides a subset of DOM and CSS.
Native layout includes Yoga flexbox and CSS grid. SkParagraph shapes
attributed runs and bidirectional text with bundled Inter and Jost fonts
and Unicode fallback. The macOS host exposes text through NSAccessibility.

## More

- [Import and reimport](cli/import-reimport.md): accepted sources, the
  generated tree, and conflict handling.
- [Interaction capture and montages](cli/capture.md): the semantic interaction
  driver, offscreen capture, and contact sheets.
- [Development loop](cli/dev.md): watch, build and reload, and its limits.
- [Custom components](cli/custom-components.md): application C++ components.
- [Scene and DesignIR schema versions](schemas.md)
