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
    assert '"${_vellum_rmlui_rmlui_src}"' in runtime_block
    assert '"${vellum_root}/rmlui" "${vellum_root}/rmlui/tests/fixtures"' not in runtime_block
    # The runtime test must go through the simulator wrapper, never a bare iOS binary.
    assert "run_ios_sim.sh" in runtime_block
    assert '"$<TARGET_FILE:vellum-rmlui-metal-ios-runtime' not in runtime_block
    assert runtime_block.count('MATCHES "simulator"') >= 2
    assert (CMAKE.parent / "run_ios_sim.sh").is_file()
    wrapper = (CMAKE.parent / "run_ios_sim.sh").read_text()
    assert "simctl spawn" in wrapper and "exit 77" in wrapper
    # The negative control must prove the exit code AND the pixel message, not WILL_FAIL.
    assert "WILL_FAIL" not in cmake
    # The metallib is copied from the configurable RmlUi build dir, never a hard-coded one.
    assert "${CMAKE_BINARY_DIR}/rmlui/metal" not in cmake
    assert cmake.count("${VELLUM_RMLUI_IOS_METAL_BUILD_DIR}/metal/vellum-rmlui-metal.metallib") == 4
    # Info.plist keys for tools that read them; the wrapper spawns the executable.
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
         b'<key>CFBundleExecutable</key><string>exe</string></dict></plist>')
STUB_XCRUN = """#!/bin/sh
case "$*" in
  "simctl help") exit 0 ;;
  "simctl list devices available -j")
    echo '{"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-18-5": [{"name": "iPhone 16", "isAvailable": true, "udid": "U"}]}}' ;;
  "simctl getenv U HOME") echo "$SIM_HOME" ;;
  "simctl spawn"*) echo "$4" > "$INSTALLED"; ls "$(dirname "$4")" > "$LISTING" ;;
esac
exit 0
"""


def run_wrapper(app_argument: str, app_directory: str, work: Path,
                sim_home: Path | None, check: bool = True) -> subprocess.CompletedProcess:
    """Run the wrapper against a stub xcrun whose getenv returns sim_home."""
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
    (bundle / "metallib").write_text("lib")
    env = dict(os.environ, PATH=f"{stub}:{os.environ['PATH']}", INSTALLED=str(installed),
               LISTING=str(work / "listing"), SIM_HOME=str(sim_home or ""))
    return subprocess.run(["/bin/sh", str(CMAKE.parent / "run_ios_sim.sh"), app_argument],
                          env=env, check=check, capture_output=True, text=True)


def device_data_dir(work: Path, udid: str = "U") -> Path:
    data = work / "custom-set" / "Devices" / udid / "data"
    data.mkdir(parents=True)
    return data


def wrapper_installs(app_argument: str, app_directory: str, work: Path) -> str:
    """The executable the wrapper hands to simctl spawn, run against a stub xcrun."""
    run_wrapper(app_argument, app_directory, work, device_data_dir(work))
    return (work / "installed").read_text().strip()


def test_wrapper_resolves_the_xcode_platform_name() -> None:
    if not Path("/usr/libexec/PlistBuddy").exists():
        return
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        # Xcode leaves this build setting unexpanded in $<TARGET_BUNDLE_DIR:...>.
        placeholder = f"{work}/Release${{EFFECTIVE_PLATFORM_NAME}}/App.app"
        spawned = wrapper_installs(placeholder, "Release-iphonesimulator", work)
        # The executable runs from a copy inside the simulator's data directory,
        # beside its resources, and the staged copy is removed afterwards.
        assert os.path.realpath(spawned).startswith(f"{os.path.realpath(work)}/custom-set/Devices/U/data/tmp/vellum-run."), spawned
        assert spawned.endswith("/App.app/exe"), spawned
        assert "Info.plist" in (work / "listing").read_text()
        assert "metallib" in (work / "listing").read_text()
        assert not list((work / "custom-set/Devices/U/data/tmp").iterdir())
        assert (work / "Release-iphonesimulator/App.app/exe").is_file()


def test_wrapper_rejects_an_unverified_guest_home() -> None:
    if not Path("/usr/libexec/PlistBuddy").exists():
        return
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        wrong = work / "elsewhere" / "data"
        wrong.mkdir(parents=True)
        for index, home in enumerate((work / "missing" / "Devices" / "U" / "data", wrong,
                                      work / "Devices" / "OTHER" / "data")):
            if home.name == "data" and home.parent.name == "OTHER":
                home.mkdir(parents=True)
            sub = work / f"case{index}"
            sub.mkdir()
            result = run_wrapper(str(sub / "a" / "App.app"), "a", sub, home, check=False)
            assert result.returncode == 1, (home, result.stdout, result.stderr)
            assert "simulator HOME" in result.stdout, result.stdout
            assert not (sub / "installed").exists(), "spawn must not run for an unverified HOME"
            assert not (home / "tmp").exists(), "nothing may be staged under an unverified HOME"


def test_wrapper_spawns_the_staged_copy_under_the_data_directory() -> None:
    if not Path("/usr/libexec/PlistBuddy").exists():
        return
    with tempfile.TemporaryDirectory() as scratch:
        work = Path(scratch)
        data = device_data_dir(work)
        run_wrapper(str(work / "a" / "App.app"), "a", work, data)
        spawned = (work / "installed").read_text().strip()
        assert os.path.realpath(spawned).startswith(os.path.realpath(data) + "/tmp/vellum-run."), spawned


if __name__ == "__main__":
    main()
    test_wrapper_resolves_the_xcode_platform_name()
    test_wrapper_rejects_an_unverified_guest_home()
    test_wrapper_spawns_the_staged_copy_under_the_data_directory()
