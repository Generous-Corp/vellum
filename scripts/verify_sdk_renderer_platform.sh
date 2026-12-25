#!/usr/bin/env bash
set -euo pipefail
lock="$1"
platform="$2"
shift 2

coordinates="$(python3 -I - "$lock" "$platform" <<'PYTHON'
import json, re, sys
lock = json.load(open(sys.argv[1]))
platform = lock.get("platforms", {}).get(sys.argv[2])
if not isinstance(platform, dict):
    raise SystemExit(f"renderer lock has no {sys.argv[2]} row")
release = platform.get("release", lock.get("milestone"))
digest = platform.get("sha256")
if not re.fullmatch(r"chrome/m[0-9]+(-attested\.[0-9]+)?", str(release)):
    raise SystemExit(f"renderer lock has an invalid release for {sys.argv[2]}")
if not re.fullmatch(r"[0-9a-f]{64}", str(digest)):
    raise SystemExit(f"renderer lock has an invalid digest for {sys.argv[2]}")
print(f"{release}\t{digest}")
PYTHON
)"
IFS=$'\t' read -r platform_release platform_digest <<< "$coordinates"
platform_digest="${platform_digest%$'\r'}"  # Python on Windows ends the line with CRLF.
python3 -I scripts/renderer_platform_evidence.py verify \
  --release "$platform_release" --platform "$platform" \
  --expected-digest "$platform_digest" "$@"
