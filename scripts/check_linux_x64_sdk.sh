#!/usr/bin/env bash
# Check the linux-x64 SDK on Ubuntu 22.04, in containers:
#
#   check_linux_x64_sdk.sh ARCHIVE CHECKSUMS VIEW_AUDIO BUNDLE FORBIDDEN_PATH OUTPUT
#
# BUNDLE is the unpacked sterile acceptance bundle, whose validator runs here.
#
# 1. With GCC 13: the bundle's validator installs the SDK, builds its consumers
#    and runs them. OUTPUT is its receipt; OUTPUT with .stdout.json, one line.
# 2. Untouched, without GCC 13 or its C++ library: every library of the SDK loads,
#    the programs built in the first container run, and the application packaged
#    there opens a window. GCC 13's packages replace
#    the system's C++ library, so the first container cannot show this.
#
# GCC 13 comes from outside Ubuntu, so nothing of it runs on this machine. The
# containers get no network, no token and no root, read only the files they
# check, and write only to a directory of their own. This script then reads the
# receipt from there as data; its caller holds it to the release.
set -euo pipefail

if [ "${1:-}" = --in-compiler ]; then
  shift
  export HOME=/work/home TMPDIR=/work/tmp
  mkdir "$HOME" "$TMPDIR" /work/consumer
  python3 "$4/validate_installed_sdk.py" --archive "$1" --checksums "$2" --view-audio-archive "$3" \
    --runner-search-root "$(dirname "$4")" --forbid-path "$5" --require-gpu-claims \
    --output /work/receipt.json
  # The same once more in a directory that stays, for the untouched system.
  python3 - "$@" <<'PY'
import json, subprocess, sys
from pathlib import Path
archive, checksums, view_audio, bundle = map(Path, sys.argv[1:5])
sys.path.insert(0, str(bundle))
import sdk_installed_consumer as consumer
verification = json.loads(subprocess.run(
    [sys.executable, str(bundle / "verify_sdk_artifact.py"), "--archive", str(archive), "--checksums", str(checksums),
     "--json"], check=True, stdout=subprocess.PIPE, text=True).stdout)
root = Path("/work/consumer")
mirror = consumer.validate_gpu_mirror_sdk(verification, archive, root, view_audio_archive=view_audio)["mirror"]
(root / "origin").write_text(
    consumer.mirror_build_origin(root / "extracted/sdk/mirror", verification["target"], mirror["origin_commit"]))
PY
  exit
fi

if [ "${1:-}" = --untouched ]; then
  export HOME=/tmp LD_BIND_NOW=1
  sdk=/work/consumer/extracted/sdk
  cxx_library="$(dpkg-query -W -f '${Version}' libstdc++6)"
  case "$cxx_library" in 12.*) ;; *) echo "not Ubuntu 22.04's C++ library: $cxx_library" >&2; exit 1 ;; esac
  if command -v g++ || [ -e /etc/apt/sources.list.d/ubuntu-toolchain-r-ubuntu-test-jammy.list ]; then exit 1; fi
  python3.11 - "$sdk" <<'PY'
import ctypes, os, sys
from pathlib import Path
libraries = [path for path in sorted(Path(sys.argv[1]).rglob("*.so*")) if path.is_file() and not path.is_symlink()]
if not libraries:
    raise SystemExit("the SDK has no library to load")
for path in libraries:
    ctypes.CDLL(str(path), mode=os.RTLD_NOW)
    print(f"loaded {path.name}")
PY
  "$sdk/bin/vellum-gpu-adapter-probe"
  /work/consumer/consumer-build/vellum-minimal-scene
  /work/consumer/mirror-consumer-build/vellum-mirror-consumer "$(cat /work/consumer/origin)"
  python3.11 "$2/installed_desktop_application.py" --open "/work/consumer/desktop application/desk-app"
  echo "the SDK runs on an untouched Ubuntu 22.04 with libstdc++6 $cxx_library"
  exit
fi

test "$#" -eq 6 || { sed -n '4,5p' "$0" >&2; exit 2; }
scripts="$(cd "$(dirname "$0")" && pwd)"
work="$(mktemp -d)"
for image in untouched compiler; do
  for attempt in 1 2 3; do
    if docker build --quiet --target "$image" --tag "vellum-sdk-check-$image" \
        --file "$scripts/linux_x64_sdk_check.Dockerfile" "$scripts"; then break; fi
    test "$attempt" -lt 3 || { echo "could not build the $image system" >&2; exit 1; }
    sleep $((attempt * 15))
  done
done
contained=(docker run --rm --network none --user "$(id -u):$(id -g)" --cap-drop ALL
  --security-opt no-new-privileges --read-only --tmpfs /tmp:exec
  --env VK_DRIVER_FILES=/usr/share/vulkan/icd.d/lvp_icd.x86_64.json
  --env VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.x86_64.json
  --volume "$scripts/check_linux_x64_sdk.sh:/check.sh:ro")
"${contained[@]}" --volume "$work:/work" --volume "$1:$1:ro" --volume "$2:$2:ro" --volume "$3:$3:ro" \
  --volume "$4:$4:ro" vellum-sdk-check-compiler bash /check.sh --in-compiler "${@:1:5}"
"${contained[@]}" --volume "$work:/work:ro" --volume "$4:$4:ro" \
  vellum-sdk-check-untouched bash /check.sh --untouched "$4"
# The receipt is text that a container wrote: a plain file of a sensible size,
# read as JSON without repeated keys and written again here.
python3 -I - "$work/receipt.json" "$6" "${6%.json}.stdout.json" <<'PY'
import json, os, stat, sys
from pathlib import Path


def unique(pairs):
    if len({key for key, _ in pairs}) != len(pairs):
        raise SystemExit("the receipt repeats a key")
    return dict(pairs)


source, output, line = map(Path, sys.argv[1:])
with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        raise SystemExit("the receipt is not a plain file")
    content = stream.read((4 << 20) + 1)
if len(content) > 4 << 20:
    raise SystemExit("the receipt is too large")
value = json.loads(content.decode("utf-8"), object_pairs_hook=unique)
output.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
line.write_text(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
PY
