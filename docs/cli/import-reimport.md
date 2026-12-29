# Import and reimport

For an extracted SDK, add its `sdk/bin` directory to `PATH` before running
`vellum import`.

The installed DesignIR backend connects the Python `vellum` CLI to
`@vellum/design-ir`. The [source support manifest](../../product/source-support.yaml)
records which routes are supported, experimental or unavailable. Check
`vellum --json doctor` for the installed SDK's target commands. Use an explicit
source type for experimental adapters and check the import diagnostics for
materialization losses.

Supported inputs include canonical `https://vellum.dev/schemas/design-ir/v1`
JSON and audio-free Pulp Figma plugin JSON or `.pulp.zip`. The Figma route
accepts format `2026.05-figma-plugin-v1`, parser `0.1.0`, and compatibility
schema `0.3`. A ZIP contains exactly one `.pulp.json` scene and its sibling
assets. Local `.fig` files and the frame or state-sequence `figma-plugin` route
are experimental. The backend also reads adapter source models with `source`,
`root` and optional `tokens`, `assets` and `diagnostics`.

The `figma` and `figma-plugin` source types both decode the pinned envelope.
Use `--frame` with a node GUID or a unique case-insensitive frame name to
import that frame as the root. Reimport pins the selected node GUID.

```sh
vellum import --source-type figma-plugin ./selection.pulp.json --frame "Overview"
vellum import --source-type figma-plugin --file ./idle.pulp.json --file ./expanded.pulp.json
vellum reimport --source ./idle.pulp.json --file ./expanded.pulp.json
```

Supply one JSON envelope per state in display order. The first frame is active.
The materialized root keeps the other decoded trees in the ordered
`dev.vellum.figma-plugin.states.v1` extension. Runtime state switching requires a
consumer of that extension. The importer snapshots the merged envelope and
copies assets from their individual export directories. Conflicting asset IDs
or paths stop the import. Reimport takes the source envelopes in the same order.

The current Pulp emitter's audio-free node vocabulary is exactly `frame`,
`text`, `ellipse`, `image`, and `vector`. The `frame` and `text` node kinds map
directly into the retained native tree, while unsupported fields on either are
still preserved and diagnosed. `ellipse` lowers explicitly to a rounded view;
`image` and `vector` remain inspectable but carry hard conversion-loss
diagnostics until the native host can paint their assets. Legacy compatibility
spellings (`button`, `col`, `input`, `label`, `panel`, `path`, and `row`) are
accepted only through the diagnosed mappings in the machine-readable support
matrix; they are not advertised as current Pulp output. Every unmaterialized
style, layout, attribute, and source field is retained in the node extension
and diagnosed. Bare 64-hex Pulp asset hashes normalize to `sha256:<hex>` and
are verified on import and on an unchanged reimport.

The route fails closed on audio-widget kinds, audio bindings, unknown node or
diagnostic kinds, and unpinned parser/schema versions. A synthetic
multi-selection root requires an explicit frame selection. Pulp's name-based extractor can promote names such as `dial`,
`slider`, `level`, or `meter` into audio widgets; until Pulp has an explicit
generic-export mode, such an export is rejected rather than guessed back into a
generic control.

Use the offline decoder for local Figma saves.

```sh
vellum import --source-type fig ./design.fig --outline
vellum import --project . --source-type fig ./design.fig --frame 0:2 --as main
vellum reimport --project . --source ./design.fig --as main
```

`--outline` lists pages, frame names, GUIDs, dimensions, and descendant counts
without writing files or requiring a project. Add `--json` for structured data.
`--frame` takes a GUID or a case-insensitive name. Use `--page` to scope name
lookup or use a GUID to resolve an ambiguous name. Omit `--frame` to use the
decoder's default frame. Reimport and design checks pin the resolved GUID. The
import snapshots the original bytes and copies referenced embedded raster
assets into the project. It uses no Figma login or network connection.
Zstd-compressed saves require Node.js 22.15 or newer. Decoded content follows
the materialization limits described above.

Experimental macOS native SDK routes cover local v0 TSX, Pencil and OpenPencil
node-tree JSON (including `.pen` files), Google Stitch screens and Google
DESIGN.md tokens. Stitch accepts recorded screen JSON or an explicitly selected
Stitch HTML export. The HTML fallback keeps visible text and reports
`ir.fallback-used`.

```sh
vellum import v0 ./panel.tsx
vellum import pencil ./panel.pen
vellum import stitch ./code.html
vellum import designmd ./DESIGN.md
vellum reimport --source ./DESIGN.md
```

For DESIGN.md, the SDK also exposes token exporters next to the importer
(`export_tailwind_v3_json`, `export_tailwind_v4_css` and `export_css_vars`).
`export_css_vars(parsed, prefix)` writes a `:root { ... }` block of custom
properties named `--<prefix>-<group>-<name>`, for example `--ds-color-primary`,
`--ds-spacing-base` and `--ds-typography-body-fontFamily`. Output is sorted by
name, and characters outside `[A-Za-z0-9_-]` in a token name become `-`. No CLI
command calls the exporters yet. The importer supports DESIGN.md 0.5.0, including grouped tokens, interleaved YAML blocks, motion tokens, Voice & Content Strategy prose, and contained external references. The color lint flags a `color-mix()` whose weight is not an explicit percentage, as DESIGN.md 0.5.0 does.

The v0 route uses the static JSX parser for host elements, inline styles and
supported Tailwind layout classes. It preserves class strings and reports
partial capture for dynamic JSX. Pass a local TSX export.

### Baked C++ and SwiftUI views

`--mode baked --emit cpp` or `--emit swiftui` writes an ownable view artifact
instead of importing into a project, so it needs no `--project`:

```sh
vellum import --source-type figma-plugin ./panel.json --mode baked --emit cpp --out src/panel_ui.cpp
vellum import pencil ./panel.pen --mode baked --emit swiftui --out Sources/Panel.swift
vellum import --source-type design-ir ./panel.ir.json --mode baked --emit cpp --out generated/
```

- **C++** writes `<name>.cpp`, `<name>.hpp` and `<name>.bindings.json`. A
  directory or extensionless `--out` gets `imported_ui.cpp`; a header path names
  the header. Available assets resolve beside the input design and are copied
  into `assets/` beside the source. Relative names that have no local
  file remain references to resources supplied by the consumer at runtime.
- **SwiftUI** writes `<Name>.swift`, `<Name>Theme.swift` and
  `<Name>.bindings.json`. The default is `ImportedPulpView.swift`.
- Sources are `design-ir`, `figma` (JSON), `figma-plugin`, `fig`, `pencil`,
  `v0` and, with `--offline`, `claude-design` and `html`. These
  exports are solved in a browser by default, which the baked emit does not run;
  `--offline` runs the bounded static parser instead (visible element text only,
  no CSS layout or runtime DOM), and the plain form exits 2. A
  DESIGN.md file is a token spec and is refused with exit 2. A JSX source is refused:
  its `--emit ir-json` output is a source wrapper, not a DesignIR. A `design-ir`
  file without a root node is refused too.
- A local `.fig` file (`--source-type fig`, or `figma` with a `.fig` path) needs
  `--frame <guid|name>` and takes `--page` to narrow a name. It decodes that one
  frame with Node, then emits it as a Figma plugin envelope. Merging several
  frames into one multi-state view is not supported.
- `--emit cpp|swiftui` without `--mode baked` exits 2.
- `--dry-run` validates assets and previews the same localized source without
  creating output files or asset directories; with `--json` each
  `data.files` entry carries its `content`.
- Fidelity losses are reported as diagnostics and in `data.losses`.
  `--strict-fidelity` fails a SwiftUI emit that has any (status
  `fidelity_failed`, exit 5, nothing written). The baked C++ lane reports losses
  without failing, so `--strict-fidelity` with `--emit cpp` exits 2.
- Exit status follows the CLI contract: 2 for usage or a refused source, 4 only
  when the emitter is not installed, 5 for any failed emit.

The installed SDK runs `sdk/bin/vellum-design-emit`; `VELLUM_DESIGN_EMIT`
overrides it. Without it the command exits 4 (`capability_unavailable`).
The Stitch route accepts a recorded Stitch screen payload (DesignIR-shaped JSON)
or a Stitch `code.html` export. A screen payload keeps its node tree. An HTML
export goes through a text-only fallback that keeps visible element text, drops
script, style and head content, records referenced asset URLs, and reports
`ir.fallback-used`. Stitch is reached only through `vellum import stitch` or
`--source-type stitch`; an untyped `.html` file is never treated as Stitch. A
reimport of a Stitch `code.html` stays on the Stitch adapter recorded in the
import lock. The route makes no Stitch service call.

Import one source per project. Pencil produces a retained tree and a token
file. DESIGN.md produces tokens and parser diagnostics without generating a
screen. A reference to an unknown token stops the import before project files
change. These routes keep the original input as a revision snapshot for
reimport and `vellum design check`.

## Detecting a source without importing

`vellum import --detect-only SOURCE` reports which design tool produced a
file or directory, its format version, and the parser version that reads it,
without importing anything or needing a project. `--report-new-format` prints
a draft detection entry for an export the manifest does not recognize, naming
the tokens it has not seen.

```sh
vellum import --detect-only ./stitch-export
vellum import --report-new-format ./stitch-export
```

The detection manifest is `--compat PATH` when given; otherwise the nearest
`compat.json` above the source, or above the working directory; otherwise the
installed SDK's `sdk/share/vellum/source-detection.json`. With `--json` the result carries
the source, versions, matched and unmatched clause kinds, confidence, and the
manifest used. A source that matches nothing exits 3 with status
`no_detected_source`. Detection reads the files only; it does not launch a
browser.

`.pulp.zip` is unpacked by the installed Python dispatcher with no external
unzip dependency. Before any member is written, the dispatcher rejects path
traversal, absolute/drive/backslash paths, links and special files, duplicate or
case-colliding names, unsupported compression, missing or multiple scene files,
and archives outside bounded member, byte, or compression-ratio limits. Vellum
stores the original archive and extracted scene as immutable snapshots. The
archive SHA-256 drives revision identity and is
recorded in the import lock, report, and snapshot provenance. Asset hashes are
still checked after extraction on import and every reimport.

The checked-in
[`pulp-emitter-generic.export.json`](../../fixtures/design-ir/pulp-emitter-generic.export.json)
and its `.pulp.zip` sibling are generated by Pulp's real `serializeExport` and
`AssetCache`, using the same `fflate.zipSync` entry shape as the pinned Pulp UI
writer. The adjacent receipt pins the Pulp commit, exact producer blobs,
generator input, fixture bytes, asset bytes, archive bytes, and fflate package
identity. Regenerate them with:

```sh
node scripts/generate_pulp_figma_fixture.mjs \
  --pulp-checkout /path/to/pulp \
  --pulp-ref origin/main \
  --esbuild-root /path/to/pulp \
  --input fixtures/design-ir/pulp-emitter-generic.input.json \
  --output-dir fixtures/design-ir
```

For the current deterministic Figma route:

1. Install the existing **Design for Pulp** Figma plugin using its
   [step-by-step guide](https://github.com/Generous-Corp/pulp/blob/main/docs/guides/figma-plugin.md).
2. Select one frame in Figma and choose **Export to Pulp**.
3. Pass the downloaded `.pulp.json` or `.pulp.zip` directly to Vellum. Do not
   unpack or rewrite it.

This exporter is an acknowledged temporary upstream dependency, not Pulp
runtime coupling: the resulting application and its installed build do not
depend on Pulp. A Vellum-owned exporter is still required before this route can
be called a fully independent public on-ramp.

From an installed local-development CLI:

```sh
vellum create "Import App" --directory ./import-app
cd ./import-app
vellum import ../revision-a.source.json --source-type figma --as main
vellum reimport --source ../revision-b.source.json --as main

# Or create and import the real Pulp container in one command:
vellum create "Figma App" --directory ./figma-app \
  --from figma ../design.pulp.zip --as main
```

Both commands support `--json`. The CLI writes deterministic, reviewable files:

```text
sources/imported/main/<revision>/       immutable source and asset snapshot
  source.pulp.zip                       original archive when ZIP was supplied
  source.json                           extracted scene used by the compiler
design/ir/sources/main.designir.json    canonical source DesignIR
design/ir/app.designir.json             active aggregate for the one-source v0
design/generated/                       component definitions and typed IDs
design/overlays/main.authored.json      developer-owned bindings and overrides
design/reports/                         import/reimport diagnostics and candidates
design/import.lock.json                 accepted active revision and hashes
tokens/imported/                        generated primitive tokens
tokens/generated/                       resolved primitive/semantic/theme layers
assets/generated/                       copied assets and provenance manifest
ui/generated/                           materialized UI and resolved bindings
src/, components/, native/              developer-owned and never rewritten
```

## Generated file drift

Inspect active generated state without changing it:

```sh
vellum design check --as main
vellum design diff --as main
```

Both operations validate the project lock, import graph, immutable snapshot
identity, authored overlay, asset hashes, and source contract. They then run the
same normalizer, overlay application, token resolution, component flattening,
and materialization code used by import/reimport entirely in memory.
`design check` returns `design_clean` or fails with `design_drift`.
`design diff` returns `design_clean` or the non-mutating `design_diff` status.
Each difference has a deterministic path, kind (`missing`, `modified`, or
`unexpected`), byte sizes, and SHA-256 identities; neither operation repairs
generated output. Use `reimport` to accept a new source or rematerialize an
unchanged one. Use Git diffs for code changes and
[PNG capture and comparison](capture.md) for changes in the rendered UI.

## Reimport conflicts

Edit `design/overlays/main.authored.json` to add bindings, reviewed aliases,
structured visual overrides, semantic tokens, or theme overrides. Reimport
reapplies that file without rewriting it. If a binding or override no longer
resolves, reimport fails, keeps the current DesignIR and lock active, and writes
the candidate DesignIR plus a conflict report for review. Fix the overlay and
rerun the same command. When only the authored overlay changed, reimporting the
same immutable source rematerializes affected generated UI, binding receipts,
and resolved token-layer receipts and reports `reimport_rematerialized`; a
second identical run reports `reimport_unchanged`. The rematerialized status
also covers repair of missing or modified tool-owned derived output; it does not
claim what caused that drift. A source snapshot revision can never be replaced
with different bytes.

Import and reimport are serialized per project from the first import-state read
through commit or rollback. A second process waits for a bounded interval rather
than deriving from a stale revision. The tool recovers a lock whose same-host
owner has exited, and conservatively reclaims incomplete lock metadata only
after a grace period; live locks are never replaced during normal waits.

The TSX application imports both `importedDesign` and `importedBindings` from
the build-provided `@vellum/imported` module. `Design` connects each generated
binding receipt's action name to a developer-owned function:

```tsx
<Design
  document={importedDesign}
  bindings={importedBindings}
  actions={{ "boards.create": () => createBoard() }}
/>
```

Application code never needs to adopt a replacement provider ID. When a
reviewed alias changes `main/create-button-v1` to
`main/create-button-v2`, reimport updates the generated receipt and leaves the
action name and TSX byte-identical. Missing actions, unsupported events, and
resolved identities absent from the imported design fail the build/runtime
render rather than silently dropping behavior.

`cli/tests/test_import_backend.py` executes this public command sequence,
checks deterministic output in different filesystem locations, proves authored
files remain byte-identical, verifies raw Pulp asset hashes (including the
unchanged-reimport path), and exercises the rejected-conflict path.
`cli/tests/test_pulp_zip.py` executes the installed dispatcher journey and the
archive security matrix, including mutation and immutable-snapshot negative
controls.

## Illustrator conversion

`vellum import illustrator artwork.ai` converts one page of PDF-compatible
`.ai` or `.pdf` to SVG and writes a provenance receipt. It needs Poppler's
`pdftocairo` on PATH or an executable selected with `VELLUM_PDF_TO_SVG`.
This is a file conversion step. The Illustrator source remains unavailable in
the support manifest until a real converter runs in an installed journey.
Existing tests use a stand-in converter.

## Claude Design and local HTML capture

The bounded capture path accepts a local HTML entry point and its relative
CSS, JavaScript and assets. Claude Design React exports must satisfy the
Claude Design fingerprint and provide that entry point. The fingerprint is the
`<script type="__bundler/template">` tag the export carries, the clause
`product/source-detection.json` names for Claude, or an explicit Claude
marker such as a `data-claude-*` attribute or generator tag. An arbitrary React
project has no importer. Preflight fingerprints the entry and stages a
bounded local source tree. Remote, `data:` and `blob:` URLs are never copied.
Traversal, backslash, missing-file, symlink, size, count and total-tree
violations fail closed.

The `html` and `claude-design` source types take one isolated Chromium capture
and pass the localized assets and capture envelope to the DesignIR backend.
The SDK needs its browser capture payload, the import backend and a compatible
browser. A missing SDK capability can return `capability_unavailable`.
`--interaction-plan FILE` can supply bounded input actions. Without a plan,
capture records the initial document. The snapshot retains the original HTML
bytes, producer fingerprint and dependency receipts. Both routes stay
unavailable for Vellum publication in the support manifest until a real browser
and native Skia/Dawn output are verified in the same run.

When an inline SVG places a label over a control, use
`<text style="pointer-events:none" ...>` for a label that should let clicks
reach the control. The importer preserves this setting on extracted text.
The macOS application host draws the label and lets the pointer reach the
shape underneath. After upgrading, reimport the HTML and rebuild the editor.
Test a press and release over the printed label and over the bare shape.

A browser import keeps a centered or right-aligned label aligned when its text
changes. The label is placed again inside the box the browser gave it, and
nothing else is laid out again. This covers `text-align` and flex centering,
including a centered label in a button or pill. A label whose alignment cannot be
told apart from its position, such as a centered icon and label sharing a row
or the rightmost label in a `space-between` row,
stays left-aligned and is counted in the `browser-text-alignment-unclear`
warning. Check those labels if your code changes them. Designs imported before
this behaviour, and Figma imports, draw as they did; reimport a browser design to
get it.

For CSS `text-transform`, capture uses the browser's displayed text, including
locale-specific case changes. The original text remains in the capture evidence.
For a square painted leaf, a centered `radial-gradient(farthest-side, ...)`
mask can cut a circular hole in the native fill. Both stops must specify the
same radius, with a transparent first color and an opaque second color.
Use pixels, a percentage or `calc(100% - 6px)` with the desired inset.
Soft masks, transformed boxes and masks on groups report
`browser-mask-unmaterialized` when visible. Check the browser and native
images before accepting the import.
