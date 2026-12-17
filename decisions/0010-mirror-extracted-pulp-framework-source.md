# Decision 0010: mirror extracted Pulp framework source into Vellum

- Date: 2026-10-10
- Status: accepted on merge; supersedes the active-tip clauses of Decisions
  0002 and 0003 and re-records two rejected alternatives of Decision 0001
- Source: no Pulp source is mirrored by this decision. The first export
  records its exact `Generous-Corp/pulp` commit in `provenance/mirror/`.

Vellum's independently written framework is a small fraction of the generic UI
surface that Pulp ships and keeps editing. Re-authoring that surface clean-room
would leave screenshot similarity as the strongest available oracle and would
keep two implementations under maintenance for the whole migration. Both
repositories are MIT-licensed under the same copyright holder; the clean-room
rule of Decisions 0001 and 0003 exists to prevent two editable owners and the
leakage of product assumptions, and this decision keeps both guarantees by
construction instead of by reimplementation.

## Extraction unit and path

Pulp first carves its generic framework into audio-free units inside Pulp. The
unit Vellum receives is a machine-generated closure manifest, not a CMake target
label: every source, header, shader, font, and generated input, the CMake
modules and compile definitions it needs, its public include roots, and its
complete transitive link edges. A clean-configure boundary gate validates each
closure before it may be exported.

Automation exports a validated closure from an exact Pulp commit to the
protected ref `refs/heads/mirror/pulp-framework`, and it lands on `main` only by
merge commit (Decision 0008). Mirrored files live under the `mirror/` root.
`provenance/mirror/` holds the append-only records of each export: the
Pulp-SHA-to-mirror-SHA commit map, the path-rename map, the export receipt, and
`blob-origins.json`, which binds every mirrored blob to the Pulp commit and path
it came from. The blob-to-origin tuple is the primary key of the extraction
ledger. Records are derived from export receipts, never written by hand. A later
export appends records and merges again; it never rewrites `main`.

## One editable owner, one direction

- Pulp remains the only editable source owner of every mirrored unit until that
  unit's ownership flip. Files under `mirror/` are read-only in Vellum: a file
  passes only while its bytes equal a recorded Pulp-origin blob, and every
  record must resolve to that blob at the cited Pulp commit and path. A manual
  edit therefore cannot pass, and Vellum carries no reverse flow into Pulp.
- Promotion readiness is a Vellum release built from the mirror at an exact
  Pulp commit, with all evidence lanes green and an owner-signed promotion
  record. From then on Vellum is the authoritative release of that unit while
  Pulp remains its authoritative source.
- The flip is a later, separately approved Pulp change that consumes the exact
  Vellum package and freezes Pulp's copy of that unit in the same change. Only
  then does Vellum become the editable owner, the export for that unit stops,
  and Pulp's 2026-10-04 temporary ownership exception ends for it. There is no
  synchronization in either direction after the flip.

## Source scopes

Vellum-native roots, as listed in `provenance/active-source-boundary.json`, keep
the Decision 0003 contamination rules unchanged: no `pulp::` namespace, no
`PULP_*` identifiers, no Pulp package or target names, no audio or plug-in SDK
references, and no byte copy of any Pulp-origin blob, whether from the
historical seed or from the mirror. Vellum-native code consumes mirrored units
only through their exported `Vellum::` identities and never defines `pulp::`
symbols, so a final image that later consumes a mirrored unit carries exactly
one definition of each.

Under `mirror/`, the `pulp::` namespace and `PULP_*` identifiers are permitted
because mirrored bytes stay identical to their origin; renaming them would
destroy the identity oracle before it has done its work. Product edges remain
forbidden there: no mirrored file may include or name Pulp's audio, DSP, MIDI,
music, plug-in format, plug-in host, GPU-audio, or product-content subsystems,
include a plug-in SDK, or link an audio framework. The per-file scan enforces
that now; the closure gate adds the link-level proof when the first closure is
exported. A mirrored graphics unit never links a Pulp-private target, and every
final linked image has exactly one Skia/Dawn provider.

Where a Vellum-native implementation deliberately diverges from a mirrored one
(the Dawn bootstrap, Chromium capture hardening, the `vellum-design-ir` schema),
the divergence is recorded per unit. A mirrored unit's first oracle is byte and
tree identity with its Pulp origin; a divergent unit's oracle is behavioral
differential evidence with negative controls. Similarity metrics are advisory
for both.

## Verifier changes

`tools/provenance/verify_extraction.py` enforces these rules and
`provenance/active-source-boundary.json` declares them:

- `active_files_matching_historical_seed_blobs: 0` becomes
  `native_files_matching_pulp_origin_blobs: 0` and
  `mirror_files_without_matching_origin_record: 0`. With `--pulp-root`, the
  verifier also proves each origin record against the Pulp history it cites.
- `forbidden_namespace_or_product_references: 0` becomes
  `native_forbidden_namespace_or_product_references: 0` and
  `mirror_audio_plugin_host_or_product_edges: 0`.
- `retired_paths_at_active_tip: 0` and `open_extraction_debts: 0` are unchanged.
- `mirror_files_without_pulp_identity_proof: 0` makes the origin rule fail closed. A record that is
  consistent with the bytes beside it proves nothing about where they came from. So a mirrored file
  passes only when a Pulp checkout proved it: the record's commit must be on Pulp `main`, and its
  path there must hold the recorded blob. The required provenance lane checks out Pulp `main`
  whenever a receipt is landed and runs that proof. Other lanes may defer it explicitly to that
  lane.
- `mirror_origin_records_naming_unlanded_receipts: 0` requires every blob-origin record to name a
  receipt listed in `provenance/mirror/receipts/index.json`.
- Export receipts (`pulp.vellum.export-receipt.v2`, verified by
  `tools/provenance/verify_mirror_export.py`) require tree equality between `HEAD:mirror` and the
  newest receipt's projected commit. The commit map, closures and origin records must agree with
  the receipt. Each closure must pass the Vellum-owned link-closure policy in
  `provenance/mirror/link-policy.json`.
- Under `mirror/`, the edge scan also rejects any include of a Pulp-kept view-audio header or of
  the product content registry. It also rejects a mirrored file that is one of those files.
- Blob-origin and receipt records are append-only by review. The verifier does not yet compare them
  against the base revision, so deleting a record is caught only by reviewing the Git history.

Building mirrored units. Vellum builds the landed units from their closure
manifests rather than from the mirrored CMake, which is partial: a closure is
the export unit. `tools/mirror/mirror_package.py` refuses to plan unless
`mirror/` equals the newest landed receipt blob for blob, each closure matches
its receipt digest, every pinned external file a closure lists matches its
recorded digest, and every generated input reproduces its recorded digest. The
native SDK carries the result under `sdk/mirror/`, and the sterile consumer
builds and runs against it. SDK payload scanning applies the mirror edge rules
to `sdk/mirror/` and the Pulp-name rules everywhere else.

## Relationship to earlier decisions

Decision 0001's rejection of "a subtree, mirror, or bidirectional
synchronization mechanism" stands for its stated reason, two editable owners;
this mirror has one owner, one direction, and automation-only writes. Its
rejection of "making Pulp consume Vellum as the initial proof" also stands:
Pulp's opt-in, release-ineligible `Vellum::Gpu` seam predates this decision and
is not evidence of independent product value.

Decision 0002 required any GPU implementation to arrive as Vellum-owned source
with Vellum public identities. Mirrored units arrive as Pulp-origin source with
exported `Vellum::` package identities; their internal namespace is renamed only
after the flip, in one mechanical commit per unit with forwarding headers.

Decision 0003's retirement of the filtered seed is unchanged: no retired prefix
returns, and the historical seed stays byte-locked. Its rule that the active
tip holds no copy of a historical blob is narrowed to native roots, and its
contamination scan is scoped as described above.

This decision does not change Vellum's authority records, the observatory, or
Pulp's change-event contract. Reconciling the per-slice authority activated on
2026-07-24 with mirrored-unit ownership is a separate, owner-acknowledged
record.

Rejected alternatives:

- clean-room reimplementation of the whole generic surface, which has no oracle
  stronger than screenshot similarity and keeps two implementations maintained;
- a squash or snapshot copy, which loses the commit map the identity oracle
  needs;
- renaming `pulp::` to a Vellum namespace during extraction, which destroys byte
  identity before it has served as the oracle;
- a bidirectional flow, or a Vellum-to-Pulp backport before the flip, which
  creates two editable owners.

## Amendment: the rename moves the units to `framework/` (2026-11-07)

The rename this decision deferred to "after the flip" lands as one commit for
every unit of the newest export, and that commit is the ownership flip for
those units. It supersedes, for them, the flip sequence in "One editable owner,
one direction" and the per-unit forwarding-header rename in "Relationship to
earlier decisions".

- **Where the units go.** The rename tool renames `pulp` to `vellum` and moves
  the whole export into the native root `framework/`, keeping its layout:
  `mirror/<path>` becomes `framework/<renamed path>`, where only
  `include/pulp/` becomes `include/vellum/`. The mirror root never holds a
  renamed file, and `mirror/` is gone once the move lands. Vellum code reaches
  no `pulp::` name, so no forwarding header is needed.
- **The transfer record.** `provenance/framework/transfer.json` pairs each Pulp
  path and blob at the export receipt's commit with its `framework/` path and
  blob, and carries the rename's specification and tool blobs. The required
  provenance lane proves that record against a Pulp checkout through the
  tool-free identity verifier: the inverse of the rename reproduces Pulp's
  bytes, and an independent forward pass reproduces the recorded tree. The
  proof is of the transfer commit's tree, not of `HEAD`'s. The commit that
  introduces the record is judged by the `framework-trusted-verify` status,
  which runs the default branch's rules: the landed rename tool must re-derive
  `framework/` and the record from the base's `mirror/`, and the commit may
  change no rule file. Once landed the record is immutable:
  `verify_extraction.py` requires it to equal its copy at the merge base, so it
  cannot be repointed at another receipt, record set or tree.
- **Three rules, the same in Pulp's freeze contract:**
  1. The renamed units are Vellum-native and editable. Generic work on them
     starts in Vellum.
  2. Pulp's frozen copies change only by `framework-backport` from a named
     Vellum commit.
  3. Pulp's copies of the UI units (canvas, render-2d, view-core,
     design-import and view-script) are deleted when Pulp consumes Vellum.
     The foundation, state-core, dataplane and gpu-device-api units stay in
     Pulp, which audio-only builds still need: there Pulp's copies become
     ordinary Pulp code again, and Vellum's renamed copies evolve
     independently.
- **The `framework/` content regime.** `framework/` is a native root with its
  own rules, checked by `verify_extraction.py`:
  - the mirror-edge table's rules, exactly as `mirror/` had them: no audio, DSP,
    MIDI, product, plug-in SDK or audio-framework edges, and no Pulp-kept file;
  - no `pulp::`, `namespace pulp` or `<pulp/` spelling anywhere in it,
    case-sensitive;
  - the native-tree checks: no symlinks, fail-closed decoding (a file the
    ratchet cannot decode is an error, not a skip), and no normalized second
    copy of a `framework/` file in any other native root;
  - `framework/external/` is third-party source, outside the name-debt
    ratchet's scope; it may hold only the transferred files, so first-party
    code cannot be placed there to escape the count, and each file is pinned
    to its recorded blob. A third-party update lands in its own reviewed pull
    request that appends an entry to the append-only
    `provenance/framework/external-updates.json`, chaining the file's previous
    blob to its new one. An updated file loses the third-party exemption: the
    collision census reads it as native, and it may not name the `vellum`
    namespace or carry Pulp, plug-in or audio-SDK names.
- **Name debt, ratcheted.** The units keep Pulp's `PULP_*` macros and `pulp-*`
  target names, and their prose names plug-in hosts. The native name rules
  `pulp-package-or-target`, `audio-plugin-sdk` and `pulp-public-namespace`
  therefore hold as a counted debt in `provenance/framework-name-debt.json`, per
  rule and file, including the units' Python generators. A count may fall but
  never rise, the committed baseline may not rise above its value at the merge
  base, and the respelling that retires the debt is a later, separate change.
- **What a native edit is still held to.** The build compiles the export's
  closures, so `framework/` keeps exactly the transferred file set: an edit may
  change a file's bytes but not add or remove one. `verify_extraction.py`
  checks the set in the required provenance lane, and `mirror_package.py`
  again when it plans the build. An edited file is held to
  the edge rules, the residual-spelling check and the ratchet; it is not
  re-proven against its closure, so an include of another framework or native
  header is policed by the edge table alone. Generated inputs (the JavaScript
  preludes, embedded data, the build-info template) are still checked against
  Pulp's closure digests through the rename's inverse, so their sources are not
  yet natively editable until 8c regenerates those digests from Vellum's own
  build, and the check is no pure-rename proof once a generator is edited.
- **Unchanged.** The installed SDK keeps its `mirror/` directory and the
  `Vellum::Mirror*` target names. Two gates stay permanent, because the units
  now share the `vellum` namespace with native code: the collision census of
  `framework/` against the native roots runs in `verify_extraction.py` (the
  required provenance lane), and the defined-symbol intersection across the
  whole `vellum` namespace of the installed mirror libraries against the native
  archives runs in the installed-mirror consumer check
  (`tools/mirror/RunMirrorConsumer.cmake`), with a planted-name control. Each
  fails when it cannot see both sides. The export receipts and blob-origin
  records stay as history; no later export applies to these units.

## Amendment: the `framework/` file set is Vellum's (2026-11-13)

The amendment above fixed `framework/` to the transferred file set and proved
the JavaScript preludes against Pulp's closure digests. Both rules end here.
They are replaced, not relaxed in place: the paragraph "What a native edit is
still held to" stays as the record of the earlier rule, and this section is
the rule in force. No export follows the transfer, so a Pulp change reaches
`framework/` as an ordinary reviewed Vellum port.

- **The ports ledger.** `provenance/framework/ports.json`, followed by one
  file per row under `provenance/framework/ports.d/`, lists every change
  to the file set after the transfer. New rows go in `ports.d/`, so two ports
  in flight at once never edit the same file. Each row names one `framework/` path,
  whether it is `added` or `removed`, its `origin`, and a `reason`. A row of
  origin `pulp` names the Pulp path and the Pulp commits the content came from,
  and a row that adds such a file records the git blob the file joins with.
  A row of origin `native` names neither, for a file Vellum wrote; its file is
  refused when its bytes are a blob the mirror's origin records list or Pulp's
  object store holds, so Pulp content copied as it is cannot pass as native.
  A row that
  adds a compilable source names the mirrored target that compiles it.
  A row that gives a Pulp-origin or transferred file another origin fails the
  provenance lane on every event, judged against the event's base; there is no
  label waiver, and an owner-approved exception needs an owner decision with a
  ruleset bypass.
- **Platform scope.** The closures say what each platform compiles; a
  ledger-added source is compiled only on the platforms its scope lists. In
  schema v2 a row that adds a compilable source may carry `platforms`, a list
  of platform keys, and a `scoped` row re-states the platform set of a source
  the ledger already adds, to the same target, so a scope changes without
  editing a landed row. A row with no scope means `macos-arm64`, the build
  every v1 row was proven on. A target declared in `units.json` takes the same
  list, and each of its sources must be scoped to every platform it lists. The
  mirror build plans for one platform at a time and refuses a platform no
  landed closure describes. Scope never touches the file set: `framework/`
  holds a scoped file on every platform. A scope change, or a removal
  followed by a new row, cannot take a source out of the `macos-arm64` build
  once it is there, and a scoped row repeats its adding row's origin, Pulp
  path and Pulp commits. A brand-new source scoped only to other platforms is
  compiled nowhere until a verified closure for one of them lands; that is
  intended, and the plan still checks that its target exists.
- **Platform closure records.** The receipt's closures describe the Darwin
  arm64 Skia build. Every other platform plans from its own record under
  `provenance/framework/platforms/<platform>/`. It holds one closure manifest
  per unit, written by Pulp's exporter from Pulp's own configure for that
  platform. The manifests carry the build graph and no file content, so they
  are not an export: files still enter `framework/` only through the transfer
  record and the ports ledger. The record pins each manifest's digest, the
  Pulp commit and exporter blob that wrote them, the configure identity and
  options digest, the runner image, the renderer asset, and the Pulp workflow
  run that exported them with the digest of the artifact it uploaded. Every
  value in the record is written by the pull request, so the provenance lane
  proves it against GitHub instead: the commit is on Pulp's main, the blob is
  Pulp's exporter at that commit, and the run is Pulp's
  `vellum-platform-closure.yml` at that commit and succeeded. The artifact it
  uploaded hashes to the record's digest and holds exactly the record's
  manifests and an `export.json` that names the record's platform, commit,
  runner image and renderer asset. A record that is unchanged since the base
  was proved when it landed, so the artifact's expiry does not fail it later.
  The mirror build refuses a platform with no record, a record
  whose pins do not hold, a closure source `framework/` lacks, and a ledger
  source whose scope leaves out the platform whose closure compiles it.
  macOS keeps the receipt's closures and needs no record.
- **The port respell.** Some Pulp names survive the transfer's rename. A
  `pulp_*` function or object defined with C linkage is linker-visible, so
  Pulp's copy and Vellum's would clash in one process.
  `provenance/framework/respell.json` lists each such name and its Vellum
  spelling (only the prefix changes). Its one kind, `extern-c`, is recognised
  from bytes and never chosen by hand: a name a file defines with C linkage,
  respelled in every `framework/` file so callers and the definition agree.
  `PULP_*` macro names clash with nothing and stay as counted name debt.

  The respell changes identifier tokens in code and comments, never a string
  or character literal or an `#include <...>` header name. The table must be
  exactly the definitions the origin bytes imply: each transferred file as
  its transfer record holds it, each ported file as Pulp has it after the
  rename. A hand-written or missing entry fails, and without a Pulp checkout
  the proof is reported deferred, never proved. No `framework/` file may keep
  a respelled name's old spelling or paste a Pulp name with `##`, and a
  transferred or ported file may spell a Pulp name the Vellum way only where
  the table's respell of its origin does. An appended Pulp-origin row's blob
  is Pulp's bytes put through the rename and then the respell. A later entry
  respells a transferred or landed ported file by an edit that must be
  exactly that respell, and the landed row's blob stays as it landed. The
  table cannot be deleted while a file still carries one of its Vellum
  spellings.
- **The file set.** `framework/` holds exactly the transfer record's paths,
  minus the ledger's removals, plus its additions. A file with neither a
  transfer record nor a ledger row fails, and so does a listed file that is
  absent. `verify_extraction.py` checks this in the required provenance lane
  and `mirror_package.py` again when it plans the build; both read the ledger
  through `tools/mirror/framework_ports.py`.
- **What a row is held to.** The ledger is append-only against the merge base:
  a landed row is never edited, reordered or deleted, and a ported file leaves
  through a later removal row. A path the transfer record lists may only be
  removed, once. Paths stay inside `framework/` and outside
  `framework/external/`, whose third-party bytes still change only through
  `external-updates.json`. Every Pulp commit a row names must be a commit on
  Pulp's main in the lane's Pulp checkout, and an added row's Pulp path must be
  a regular file (mode 100644 or 100755) at the last commit it names. A removed
  row's Pulp path is not looked up: Pulp may have deleted the file in the named
  commits or never held it at that path, and the row grants nothing, since the
  file's absence from `framework/` is what the file set checks. The proof reads
  the checkout, never the row's text, and fails closed without one.
- **A Pulp row's file is Pulp's bytes.** For an added row of origin `pulp`,
  the recorded blob must be the blob of Pulp's file at the last named commit,
  put through the rename the transfer used (the transfer record's rename
  table, applied as the transfer proof applies it), and the `framework/` path
  must be the path that rename gives the Pulp path. The provenance lane proves
  this against the Pulp checkout and fails closed without one. In the change
  that appends the row, the file in `framework/` must be exactly the recorded
  blob; that check needs no Pulp checkout, so every lane runs it. After the
  row has landed the file is ordinary framework source and a reviewed edit
  may change it. A port that deliberately differs from Pulp, by one byte or by
  a respelled name the rename table does not cover, is not a `pulp` row. It is
  a `native` row, it names no Pulp commit, and its observatory events stay
  with the owner.
- **A ported file is framework content.** It is held to the edge rules, the
  residual-spelling check and the collision census like every other file
  there. The name-debt baseline may only fall, so a ported file starts with no
  `PULP_*`, `pulp-*` or plug-in-host debt and none can be recorded for it.
- **The build compiles the ledger.** The mirror build plan compiles each
  closure's sources, leaves out a source the ledger removed, and adds each
  ledger-added source to the target its row names. A row naming a target no
  closure builds fails the plan unless `provenance/framework/units.json`
  declares that target. A ledger row cannot remove a file the plan
  generates from: `core/canvas/CMakeLists.txt`,
  `core/runtime/include/vellum/runtime/build_info.hpp.in`,
  `core/view/cmake/PulpViewJsPreludes.cmake`, `core/view/js/embed_js.py`, the
  binary-data encoder `tools/cmake/scripts/encode_binary_data.py`, and every
  JavaScript or binary-data source those producers still list. The plan fails
  on such a removal until the producer stops naming the file. Nor can a row
  remove the last file of an include directory a closure names: the directory
  is then gone from the checkout and the plan refuses it.
- **Targets no closure builds.** The closures describe only what Pulp
  exported, so a port that needs a new library or executable declares it in
  `provenance/framework/units.json`. Each entry names the target, its type
  (`STATIC_LIBRARY` in a new unit, which gets its own package library, or
  `EXECUTABLE`, built and not installed), its sources, its include directories
  under `framework/`, its compile definitions, its link targets and a reason.
  Nothing is inferred from the sources. Every listed source must be a
  ledger-added file whose row names the same target, and every row naming a
  declared target must be listed, so a file compiles only where both say it
  does. A target links mirrored library targets, declared libraries listed
  before it, and the targets of a `cmake` dependency recipe; anything else is
  refused. A recipe no closure pins must carry its own commit and source in
  `DEPENDENCIES`, and its license file ships with the package. It compiles
  with the include directories of each mirrored library it links and that
  unit's interface definitions. A declared name may not take a closure target,
  a recipe target or a closure unit, and carries no Pulp name, since the name
  debt may only fall. `verify_extraction.py` holds the manifest against the
  ledger and `mirror_package.py` holds it against the closures and recipes.
- **Preludes are generated from Vellum's sources.** While the prelude producer,
  its embedder and every JavaScript source are still their transferred blobs,
  the generated preludes must match the closure digests as before. Every
  prelude input the producer lists must be a file of the `framework/` file
  set. That confines the listed inputs, not the embedder: `embed_js.py` is
  transferred code that runs during the build, so an edit to it is an ordinary
  reviewed edit of a `framework/` file and can change what is embedded, as an
  edit to any compiled source can change what ships. Once any of
  them is edited or joined through the ledger, the preludes are Vellum's own:
  the plan generates them twice and fails unless both runs give the same
  bytes, and it records their digests. The build-info header and the embedded
  binary data are still proved against the closure digests.
- **Review.** The ledger and the unit manifest are data, judged mechanically,
  and are not release-path files: a port lands by normal review. The rules that judge it
  (`tools/provenance/`, `tools/mirror/`) stay release-path files.
  `transfer.json` stays immutable.
- **Observatory.** A porting agent may classify the observatory events of its
  own port when the ledger row names the Pulp commits
  (`provenance/pulp-observatory/README.md`). Every other event under
  `framework/` stays with the owner.
