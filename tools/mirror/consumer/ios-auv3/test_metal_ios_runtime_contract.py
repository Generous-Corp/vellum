#!/usr/bin/env python3
"""Check the headless iOS Metal runtime contract without launching a simulator."""

import os
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[4]
CMAKE = ROOT / "tools/mirror/consumer/ios-auv3/CMakeLists.txt"
HARNESS = ROOT / "rmlui/tests/metal/cpu_vs_metal_test.mm"


def main() -> None:
    cmake = CMAKE.read_text()
    harness = HARNESS.read_text()
    runtime_block = cmake[cmake.index("if(VELLUM_RMLUI_IOS_METAL_RUNTIME_TEST)"):]
    assert '"${_vellum_rmlui_rmlui_src}/Tests/Data/VisualTests"' in cmake
    assert '"${vellum_root}/rmlui" "${vellum_root}/rmlui/tests/fixtures"' not in runtime_block
    assert '"${_vellum_rmlui_rmlui_src}" "${vellum_root}/rmlui/tests/fixtures"' not in runtime_block
    # The runtime test must go through the simulator wrapper, never a bare iOS binary.
    assert "run_ios_sim.sh" in runtime_block
    assert '"$<TARGET_FILE:vellum-rmlui-metal-ios-runtime' not in runtime_block
    assert runtime_block.count('MATCHES "simulator"') >= 2
    assert (CMAKE.parent / "run_ios_sim.sh").is_file()
    wrapper = (CMAKE.parent / "run_ios_sim.sh").read_text()
    assert "simctl install" in wrapper
    assert "simctl launch --console-pty --wait-for-exit" in wrapper
    assert "xcrun simctl spawn" not in wrapper
    assert 'simctl install "$udid" "$app"' in wrapper
    # The negative control must prove the exit code AND the pixel message, not WILL_FAIL.
    assert "WILL_FAIL" not in cmake
    # The metallib is copied from the configurable RmlUi build dir, never a hard-coded one.
    assert "${CMAKE_BINARY_DIR}/rmlui/metal" not in cmake
    assert cmake.count("${VELLUM_RMLUI_IOS_METAL_BUILD_DIR}/metal/vellum-rmlui-metal.metallib") == 4
    # Info.plist keys for tools that read them; the wrapper launches the installed bundle.
    for target in ("vellum-rmlui-metal-ios-runtime", "vellum-rmlui-metal-ios-runtime-control"):
        assert f'MACOSX_BUNDLE_GUI_IDENTIFIER "org.vellum.{target}"' in cmake, target
        for key in ("BUNDLE_NAME", "BUNDLE_VERSION", "SHORT_VERSION_STRING", "LONG_VERSION_STRING"):
            assert f"MACOSX_BUNDLE_{key}" in cmake, key
    control = (CMAKE.parent / "run_ios_sim_negative_control.sh").read_text()
    assert "negative control: expected pixel 255, got" in control
    assert "run_ios_sim_negative_control.sh" in cmake
    assert "${VELLUM_RMLUI_IOS_METAL_RUNTIME_TEST})" in cmake
    for marker in (
        "progress: Metal device",
        "progress: Native context constructed",
        "progress: document loaded",
        "progress: render",
        "progress: readback",
        "progress: comparison",
        "watchdog: stuck in",
    ):
        assert marker in harness, marker


PLIST = (b'<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
         b'<key>CFBundleIdentifier</key><string>org.vellum.test</string>'
         b'</dict></plist>')
STUB_XCRUN = """#!/bin/sh
case "$*" in
  "simctl help") exit 0 ;;
  "simctl list devices available -j")
    echo '{"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-18-5": [{"name": "iPhone 16", "isAvailable": true, "udid": "U"}]}}' ;;
  "simctl install"*) echo install >> "$INSTALLED" ;;
  "simctl launch"*) echo launch >> "$INSTALLED" ;;
esac
exit 0
"""


def wrapper_installs_and_launches(app_argument: str, app_directory: str, work: Path) -> list[str]:
    """The wrapper installs and launches the bundle through simctl."""
    stub = work / "bin"
    stub.mkdir(exist_ok=True)
    (stub / "xcrun").write_text(STUB_XCRUN)
    (stub / "xcrun").chmod(0o755)
    bundle = work / app_directory / "App.app"
    bundle.mkdir(parents=True)
    (bundle / "Info.plist").write_bytes(PLIST)
    (bundle / "exe").write_text("#!/bin/sh\n")
    (bundle / "exe").chmod(0o755)
    installed = work / "installed"
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", INSTALLED=str(installed))
    subprocess.run(["/bin/sh", str(CMAKE.parent / "run_ios_sim.sh"), app_argument],
                   env=env, check=True, capture_output=True)
    return installed.read_text().splitlines()


def test_wrapper_resolves_the_xcode_platform_name() -> None:
    if not Path("/usr/libexec/PlistBuddy").exists():
        return
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        # Xcode leaves this build setting unexpanded in $<TARGET_BUNDLE_DIR:...>.
        placeholder = f"{work}/Release${{EFFECTIVE_PLATFORM_NAME}}/App.app"
        events = wrapper_installs_and_launches(placeholder, "Release-iphonesimulator", work)
        assert events == ["install", "launch"], events


if __name__ == "__main__":
    main()
    test_wrapper_resolves_the_xcode_platform_name()
