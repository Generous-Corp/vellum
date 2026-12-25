#!/bin/bash
# ship-scan.sh PLATFORM (linux-x64 or darwin-arm64): can a project made by the
# released `pulp create` be packaged? Prints the scanner's whole answer.
set -uo pipefail
p=$1; V=${PULP_V:-1.309.0}; R=https://github.com/Generous-Corp/pulp/releases/download/v$V
W=$RUNNER_TEMP/scan; mkdir -p "$W/cli"; cd "$W"
curl -fsSL "$R/SHA256SUMS" -o SHA256SUMS; curl -fsSL "$R/pulp-$p.tar.gz" -o cli.tgz
grep "pulp-$p.tar.gz\$" SHA256SUMS; shasum -a 256 cli.tgz; tar xzf cli.tgz -C cli
pulp=$(find "$W/cli" -type f -name pulp | head -1); echo "cli $pulp"
git config --global user.name probe; git config --global user.email probe@example.invalid
"$pulp" create demo > create.log 2>&1; echo "create exit $?"; tail -5 create.log
cd demo || { tail -40 ../create.log; exit 1; }
"$pulp" build > ../b.log 2>&1; echo "build exit $?"
if [ "$(uname)" = Darwin ]; then echo "##### pulp ship sign"; "$pulp" ship sign --identity - 2>&1 | tail -80; fi
echo "##### pulp ship package"; "$pulp" ship package --version 1.0.0 2>&1 | tail -90; ls -l artifacts 2>/dev/null
echo "##### markers in every built plug-in"
for d in build build-ship; do find $d -path '*/_deps' -prune -o -type f \( -name '*.so' -o -name '*.clap' -o -perm -u+x \) -print 2>/dev/null | while read -r f; do
  file "$f" | grep -qE 'ELF|Mach-O' || continue
  for m in PULP_DEV_HOT_RELOAD PULP_PARTIAL_REPAINT PULP_SKP_CAPTURE_DIR PULP_PARTIAL_RENDERING_DEBUG PULP_TEST_POINTER_DRAG PULP_EMBED_GPU_FRAME_STAT PULP_RELOAD_LOGIC_PATH PULP_RELOAD_DEV_WATCHER_ACTIVE; do grep -qa $m "$f" && echo "$f: $m"; done; done; done
exit 0
