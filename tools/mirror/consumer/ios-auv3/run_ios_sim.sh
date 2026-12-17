#!/bin/sh
# Run an iOS simulator app bundle under `xcrun simctl` and propagate its exit code.
# usage: run_ios_sim.sh <App.app> [args...]
# Exits 77 (CTest SKIP_RETURN_CODE) when no simulator runtime/device is available.
set -u
app="$1"; shift
# The Xcode generator expands $<TARGET_BUNDLE_DIR:...> to a path that still
# holds the build setting Xcode substitutes at build time. This wrapper runs
# simulator bundles only.
app=$(printf '%s' "$app" | sed 's/\${EFFECTIVE_PLATFORM_NAME}/-iphonesimulator/')
command -v xcrun >/dev/null 2>&1 || { echo "skip: xcrun missing"; exit 77; }
xcrun simctl help >/dev/null 2>&1 || { echo "skip: simctl unavailable"; exit 77; }
udid=$(xcrun simctl list devices available -j 2>/dev/null | python3 -c '
import json,sys
d=json.load(sys.stdin)["devices"]
for rt in sorted(d):
    if "iOS" not in rt: continue
    for x in d[rt]:
        if x.get("isAvailable") and x["name"].startswith("iPhone"):
            print(x["udid"]); sys.exit(0)
' 2>/dev/null)
[ -n "${udid:-}" ] || { echo "skip: no available iOS simulator device"; exit 77; }
xcrun simctl boot "$udid" 2>/dev/null || true
xcrun simctl bootstatus "$udid" -b >/dev/null 2>&1 || { echo "skip: simulator failed to boot"; exit 77; }
# Spawn the bundle's executable in the simulator rather than installing the
# app: installd refuses an unsigned bundle built by the Xcode generator with
# "Missing bundle ID" even though its Info.plist names one (hosted runs
# 49510567281, 49505951528 and 49616326878 all failed that way). The test needs
# no app lifecycle, so `simctl install` is deliberately not used.
#
# Host-side staging is valid because on macOS a device's data directory is an
# ordinary host directory (<device set>/Devices/<udid>/data) that the simulator
# process sees as its own HOME. `simctl getenv <udid> HOME` returns that same
# directory, so files copied there from the host are visible to `simctl spawn`.
# That mapping is verified below instead of assumed: HOME must exist on the
# host and resolve to .../Devices/<udid>/data, and the staged executable must
# exist on the host before it is spawned.
exe=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Info.plist" 2>/dev/null) \
    && [ -n "$exe" ] && [ -x "$app/$exe" ] \
    || { echo "error: no executable named by $app/Info.plist"; exit 1; }
home=$(xcrun simctl getenv "$udid" HOME 2>/dev/null)
[ -n "$home" ] || home="$HOME/Library/Developer/CoreSimulator/Devices/$udid/data"
real_home=$(cd "$home" 2>/dev/null && pwd -P) \
    || { echo "error: simulator HOME '$home' is not a host-visible directory; cannot stage the bundle"; exit 1; }
case "$real_home" in
    */Devices/"$udid"/data) ;;
    *) echo "error: simulator HOME '$home' (resolved '$real_home') is not the device data directory .../Devices/$udid/data; refusing to stage"; exit 1 ;;
esac
mkdir -p "$real_home/tmp" || { echo "error: cannot create $real_home/tmp"; exit 1; }
stage=$(mktemp -d "$real_home/tmp/vellum-run.XXXXXX") || { echo "error: cannot stage the bundle in $real_home/tmp"; exit 1; }
trap 'rm -rf "$stage"' EXIT
cp -R "$app" "$stage/" || { echo "error: cannot copy $app into the simulator"; exit 1; }
staged="$stage/$(basename "$app")/$exe"
[ -x "$staged" ] || { echo "error: staged executable $staged is missing after copy"; exit 1; }
xcrun simctl spawn "$udid" "$staged" "$@"
status=$?
exit "$status"
