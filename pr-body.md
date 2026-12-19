### Record the hosted Android ARM64 closure

Bind the Android ARM64-v8a platform record and nine generated manifests to the hosted Pulp export at [run 50081824490](https://github.com/Generous-Corp/pulp/actions/runs/50081824490). The verifier checked live workflow metadata, the archived ZIP, runner policy, mirror discovery, and provenance discovery. The renderer asset and exporter blob remain pinned in the record.

## Generated manifests

These nine files are generated data from the Pulp closure artifact. Reviewers verify them by rerunning the command below, which checks the ZIP SHA-256, exact ZIP member set, export metadata, each manifest digest, byte equality with the checked-in file, and the manifest binding digest.

- `provenance/framework/platforms/android-arm64-v8a/canvas.json`
- `provenance/framework/platforms/android-arm64-v8a/dataplane.json`
- `provenance/framework/platforms/android-arm64-v8a/design-import.json`
- `provenance/framework/platforms/android-arm64-v8a/foundation.json`
- `provenance/framework/platforms/android-arm64-v8a/gpu-device-api.json`
- `provenance/framework/platforms/android-arm64-v8a/render-2d.json`
- `provenance/framework/platforms/android-arm64-v8a/state-core.json`
- `provenance/framework/platforms/android-arm64-v8a/view-core.json`
- `provenance/framework/platforms/android-arm64-v8a/view-script.json`

```sh
python3 - <<'PY'
import hashlib, importlib.util
from pathlib import Path
spec = importlib.util.spec_from_file_location("platform_closures", "tools/mirror/platform_closures.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
repo = Path.cwd()
record, units = module.load_record(repo, "android-arm64-v8a")
archive = (repo.parent / "pulp-closure-50081824490/artifact.zip").read_bytes()
module.verify_export_artifact(repo, "android-arm64-v8a", record, archive)
print(f"PASS {len(archive)} bytes {hashlib.sha256(archive).hexdigest()}")
PY
```

The archived ZIP is 89,298 bytes with SHA-256 `1585f068da30fab79e27f2f7ea2fa314621cff431c33227338ae9b1e90824cdb`.

## Verification

- Live workflow metadata is `completed` and `success`, at Pulp commit `5f4faf4d03d91e7c6f99989c49330a5f411eb877`, using `.github/workflows/vellum-platform-closure.yml` in `Generous-Corp/pulp`.
- Runner policy passed 176 tests.
- Mirror discovery passed 925 tests with 7 skips.
- Provenance discovery passed 174 tests.
- Focused Android build-info and platform-target tests passed 4 and 26 tests respectively.
- Shipyard’s generated-data accounting matches the precedent in Vellum PR 1322. The nine manifests are generated paths covered by `forbidden-deps`, while the index, record, SDK mapping, and probe changes are the reviewer-visible proof surface.

Shipyard reports 11,751 counted changed lines because it counts `record.json` and the proof inputs. The nine generated manifests remain the excluded generated-data portion, matching the merged PR 1322 layout and review procedure.

The local gates still need a host run because the sandbox denies process inspection in the sterile proof VM. No browser or GUI test was launched in this lane.

## Lane lessons applied

Items 1 and 2 apply to fail-closed ZIP, workflow, and manifest verification. Item 6 was reviewed against PR 1322’s generated-manifest layout. Items 9 and 10 apply to the committed exact head and the Android index/probe regression checks. Items 3, 4, 5, 7, and 8 have no matching change here.
