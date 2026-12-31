#!/usr/bin/env python3
"""Build an app from a packed Android SDK and check it on a headless emulator.

The script unpacks the archive, builds one APK from it, boots its own emulator with
its own device, keys and adb server, and judges the app by its log and by screenshots
of the composited display. Any missing evidence fails the run.
"""
from __future__ import annotations

import argparse
import colorsys
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import struct
import subprocess
import sys
import tarfile
import time
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
CONSUMER = ROOT / "tools/mirror/consumer/android-installed"
PACKAGE = "org.example.vellumtest"
LIBRARY = "libvellum_installed_test.so"
ARCHITECTURES = {"arm64-v8a": "arm64", "x86_64": "x86_64"}  # ABI: the emulator's name for it
API = 26
IMAGE = "system-images;android-34;google_apis;{abi}"
CONSOLE_PORT = 5682
SERIAL = f"emulator-{CONSOLE_PORT}"
ADB_SERVER_PORT = 5039
DENSITY = 2.0
CARD = (240, 300)  # logical size of the card at the centre of the scene
QUADRANTS = {(0.1, 0.1): (255, 0, 0), (0.9, 0.1): (0, 255, 0),
             (0.1, 0.9): (0, 0, 255), (0.9, 0.9): (255, 255, 0)}
GREY, MAGENTA = (128, 128, 128), (255, 0, 255)
# Every library an app may load that the SDK does not ship. All are in the NDK's public list.
SYSTEM_LIBRARIES = frozenset({"libGLESv1_CM.so", "libGLESv2.so", "libandroid.so", "libc.so",
                              "libdl.so", "liblog.so", "libm.so", "libvulkan.so"})


class CheckFailed(RuntimeError):
    """The app or the SDK did not do what the check requires."""


def run(command: list[str | Path], **options) -> subprocess.CompletedProcess[str]:
    result = subprocess.run([str(part) for part in command], capture_output=True, text=True,
                            check=False, **options)
    if result.returncode != 0:
        raise CheckFailed(f"{Path(str(command[0])).name} failed ({result.returncode}):\n"
                          f"{(result.stdout + result.stderr)[-4000:]}")
    return result


# Screenshots -----------------------------------------------------------------

class Screen:
    """A raw `screencap`: width, height, pixel format, colour space, then RGBA rows."""

    def __init__(self, raw: bytes) -> None:
        if len(raw) < 16:
            raise CheckFailed("screencap returned no image")
        self.width, self.height, pixel_format = struct.unpack_from("<III", raw)
        header = len(raw) - self.width * self.height * 4
        if pixel_format != 1 or header not in (12, 16):
            raise CheckFailed(f"unexpected screencap layout: format {pixel_format}, header {header}")
        self.pixels = raw[header:]

    def at(self, x: float, y: float) -> tuple[int, int, int]:
        x, y = int(x), int(y)
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise CheckFailed(f"point {x},{y} is off the {self.width}x{self.height} screen")
        start = (y * self.width + x) * 4
        return tuple(self.pixels[start:start + 3])

    def save(self, path: Path) -> None:
        rows = b"".join(b"\0" + self.pixels[y * self.width * 4:(y + 1) * self.width * 4]
                        for y in range(self.height))

        def chunk(kind: bytes, body: bytes) -> bytes:
            return (struct.pack(">I", len(body)) + kind + body
                    + struct.pack(">I", zlib.crc32(kind + body)))

        header = struct.pack(">IIBBBBB", self.width, self.height, 8, 6, 0, 0, 0)
        path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                         + chunk(b"IDAT", zlib.compress(rows, 1)) + chunk(b"IEND", b""))


def near(actual: tuple[int, int, int], wanted: tuple[int, int, int], tolerance: int = 8) -> bool:
    return len(actual) == len(wanted) == 3 and all(
        abs(a - b) <= tolerance for a, b in zip(actual, wanted))


def expect_colour(screen: Screen, name: str, point: tuple[float, float],
                  wanted: tuple[int, int, int]) -> None:
    actual = screen.at(*point)
    if not near(actual, wanted):
        raise CheckFailed(f"{name} at {int(point[0])},{int(point[1])} is {actual}, not {wanted}")


def hue_buckets(screen: Screen, left: float, top: float, width: float, height: float) -> int:
    """How many of twelve hue ranges hold at least 20 strongly coloured pixels."""
    counts = [0] * 12
    for y in range(int(top), int(top + height)):
        for x in range(int(left), int(left + width)):
            hue, saturation, value = colorsys.rgb_to_hsv(*(part / 255 for part in screen.at(x, y)))
            if saturation > 0.4 and value > 0.4:
                counts[int(hue * 12) % 12] += 1
    return sum(count >= 20 for count in counts)


def ink(screen: Screen, left: float, top: float, width: float, height: float) -> set[tuple[int, int]]:
    """The dark pixels of a region, relative to its corner."""
    return {(x, y) for y in range(int(height)) for x in range(int(width))
            if sum(screen.at(left + x, top + y)) < 384}


def difference(first: set[tuple[int, int]], second: set[tuple[int, int]]) -> float:
    """The share of all inked pixels that only one of the two regions has."""
    return len(first ^ second) / max(1, len(first | second))


class Layout:
    """Where the app's view sits on the screen, from its own log line."""

    def __init__(self, line: str) -> None:
        values = fields(line)
        self.x, self.y = int(values["x"]), int(values["y"])
        self.width, self.height = int(values["width"]), int(values["height"])
        self.density = float(values["density"])

    def fraction(self, x: float, y: float) -> tuple[float, float]:
        return self.x + self.width * x, self.y + self.height * y

    def card(self, x: float, y: float) -> tuple[float, float]:
        """A point given in the card's logical coordinates."""
        return (self.x + self.width / 2 + (x - CARD[0] / 2) * self.density,
                self.y + self.height / 2 + (y - CARD[1] / 2) * self.density)


def check_scene(screen: Screen, layout: Layout,
                button: tuple[int, int, int],
                quadrants: dict[tuple[float, float], tuple[int, int, int]] = QUADRANTS) -> dict[str, float]:
    for (x, y), colour in quadrants.items():
        expect_colour(screen, "quadrant", layout.fraction(x, y), colour)
    expect_colour(screen, "card", layout.card(5, 5), (255, 255, 255))
    expect_colour(screen, "button", layout.card(120, 250), button)
    size = 90 * layout.density
    emoji = hue_buckets(screen, *layout.card(20, 15), size, size)
    control = hue_buckets(screen, *layout.card(130, 15), size, size)
    if emoji < 4:
        raise CheckFailed(f"the emoji shows {emoji} hue ranges, not at least 4")
    if control != 0:
        raise CheckFailed(f"the unassigned code point shows {control} hue ranges, not 0")
    # A missing glyph draws the same box every time, so a real letter differs from the
    # box and from another letter.
    box = ink(screen, *layout.card(130, 15), size, size)
    first = ink(screen, *layout.card(20, 115), size, size)
    second = ink(screen, *layout.card(130, 115), size, size)
    if not box or not first or not second:
        raise CheckFailed("the missing-glyph box or a Thai letter drew nothing")
    thai = min(difference(first, box), difference(second, box), difference(first, second))
    if thai < 0.2:
        raise CheckFailed(f"a Thai letter is the missing-glyph box: they differ by {thai:.2f}")
    return {"emoji_hues": emoji, "unassigned_hues": control, "thai_difference": round(thai, 2)}


def fields(line: str) -> dict[str, str]:
    """The key=value pairs of a log line. The last one may hold spaces."""
    return {key: value.strip() for key, value in
            re.findall(r"([\w-]+)=(.*?)(?=\s[\w-]+=|$)", line)}


def expect_fields(line: str, **wanted: str) -> dict[str, str]:
    values = fields(line)
    wrong = {key: values.get(key.replace("_", "-")) for key, value in wanted.items()
             if values.get(key.replace("_", "-")) != value}
    if wrong:
        raise CheckFailed(f"expected {wanted} in: {line}")
    return values


# Building --------------------------------------------------------------------

def unpack(archive: Path, digest: str, destination: Path) -> Path:
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != digest:
        raise CheckFailed(f"{archive.name} has SHA-256 {actual}, not {digest}")
    destination.mkdir()
    with tarfile.open(archive) as stream:
        stream.extractall(destination, filter="data")
    configs = list(destination.glob("**/lib/cmake/Vellum/VellumConfig.cmake"))
    if len(configs) != 1:
        raise CheckFailed(f"{archive.name} holds {len(configs)} Vellum packages, not 1")
    return configs[0].parents[3]


def needed(readelf: Path, library: Path) -> list[str]:
    return re.findall(r"\(NEEDED\)\s+Shared library: \[(.+?)\]", run([readelf, "-d", library]).stdout)


def runtime_libraries(readelf: Path, app: Path, prefix: Path) -> list[Path]:
    """The app and every SDK library it needs. An unknown name is an SDK or app defect."""
    shipped = {path.name: path for path in prefix.rglob("*.so")}
    found: dict[str, Path] = {}
    pending = [app]
    while pending:
        library = pending.pop()
        if library.name in found:
            continue
        found[library.name] = library
        for name in needed(readelf, library):
            if name in shipped:
                pending.append(shipped[name])
            elif name not in SYSTEM_LIBRARIES:
                raise CheckFailed(f"{library.name} needs {name}, which the SDK does not ship")
    return list(found.values())


def build_apk(args: argparse.Namespace, prefix: Path, work: Path) -> Path:
    source, build = work / "consumer", work / "build"
    shutil.copytree(CONSUMER, source)
    run(["cmake", "-S", source, "-B", build, "-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release",
         f"-DCMAKE_TOOLCHAIN_FILE={args.ndk}/build/cmake/android.toolchain.cmake",
         f"-DANDROID_ABI={args.abi}", f"-DANDROID_PLATFORM=android-{API}",
         f"-DVELLUM_SDK_PREFIX={prefix}"])
    run(["cmake", "--build", build, "--parallel", "4"])
    readelf = next((args.ndk / "toolchains/llvm/prebuilt").glob("*/bin/llvm-readelf"))
    libraries = runtime_libraries(readelf, build / LIBRARY, prefix)

    environment = {**os.environ, "JAVA_HOME": str(args.java_home)}
    java, tools = args.java_home / "bin", args.build_tools
    platform = args.platform / "android.jar"
    classes, stage = work / "classes", work / "apk"
    classes.mkdir()
    stage.mkdir()
    run([java / "javac", "--release", "11", "-classpath", platform, "-d", classes,
         *sorted((source / "java").rglob("*.java"))])
    run([tools / "d8", "--release", "--lib", platform, "--min-api", str(API), "--output", stage,
         *sorted(classes.rglob("*.class"))], env=environment)
    assets = work / "assets"
    shutil.copytree(prefix / "share/vellum/fonts", assets / "fonts")
    unsigned, aligned, apk = (work / name for name in ("unsigned.apk", "aligned.apk", "test.apk"))
    run([tools / "aapt2", "link", "-I", platform, "--manifest", source / "AndroidManifest.xml",
         "-A", assets, "-o", unsigned])
    # The SDK archive's files are dated 1970, which ZIP cannot store.
    with zipfile.ZipFile(unsigned, "a", strict_timestamps=False) as package:
        package.write(stage / "classes.dex", "classes.dex")
        # Stored and page-aligned, so the loader maps the libraries straight from the APK.
        for library in sorted(libraries):
            package.write(library, f"lib/{args.abi}/{library.name}", zipfile.ZIP_STORED)
    run([tools / "zipalign", "-P", "16", "4", unsigned, aligned])
    store = work / "test.keystore"
    run([java / "keytool", "-genkeypair", "-keystore", store, "-storepass", "android", "-alias",
         "test", "-keyalg", "RSA", "-validity", "30", "-dname", "CN=Vellum installed test"])
    run([tools / "apksigner", "sign", "--ks", store, "--ks-pass", "pass:android", "--out", apk,
         aligned], env=environment)
    return apk


# The emulator ------------------------------------------------------------------

def configuration_number(dump: str) -> str:
    """The number Android raises with every change of its global configuration."""
    match = re.search(r"mGlobalConfiguration=\{.*? s\.(\d+)[ }]", dump)
    if match is None:
        raise CheckFailed("dumpsys reported no global configuration")
    return match.group(1)


def create_device(home: Path, sdk: Path, image: str) -> None:
    """Describe a new virtual device named vellum, using a system image that is already installed."""
    parts = image.split(";")
    directory = "/".join(parts)
    if (len(parts) != 4 or parts[0] != "system-images" or parts[3] not in ARCHITECTURES
            or not (sdk / directory).is_dir()):
        raise CheckFailed(f"the Android SDK has no system image {image}")
    device = home / "vellum.avd"
    device.mkdir(parents=True)
    (home / "vellum.ini").write_text(f"avd.ini.encoding=UTF-8\npath={device}\ntarget={parts[1]}\n")
    (device / "config.ini").write_text(
        f"avd.ini.encoding=UTF-8\nPlayStore.enabled=no\nabi.type={parts[3]}\n"
        f"hw.cpu.arch={ARCHITECTURES[parts[3]]}\n"
        f"image.sysdir.1={directory}/\ntag.id={parts[2]}\nhw.lcd.density={int(160 * DENSITY)}\n"
        "hw.lcd.width=1080\nhw.lcd.height=1920\nhw.ramSize=3072\nhw.cpu.ncore=4\nhw.keyboard=no\n"
        "hw.mainKeys=no\nhw.accelerometer=yes\nhw.initialOrientation=portrait\n"
        "disk.dataPartition.size=6G\n")


class Emulator:
    """One headless emulator with its own device, keys and adb server."""

    def __init__(self, sdk: Path, work: Path, gpu: str, image: str) -> None:
        home = work / "android-home"
        create_device(home / "avd", sdk, image)
        self.environment = {**os.environ, "ANDROID_HOME": str(sdk), "ANDROID_SDK_ROOT": str(sdk),
                            "ANDROID_USER_HOME": str(home), "ANDROID_EMULATOR_HOME": str(home),
                            "ANDROID_AVD_HOME": str(home / "avd"),
                            "ANDROID_ADB_SERVER_PORT": str(ADB_SERVER_PORT)}
        self.environment.pop("ADB_SERVER_SOCKET", None)
        self.adb_path = sdk / "platform-tools/adb"
        self.log = work / "emulator.log"
        with self.log.open("wb") as output:
            self.process = subprocess.Popen(
                [str(sdk / "emulator/emulator"), "-avd", "vellum", "-port", str(CONSOLE_PORT),
                 "-no-window", "-no-audio", "-no-boot-anim", "-no-snapshot", "-no-metrics",
                 "-gpu", gpu], stdout=output, stderr=subprocess.STDOUT, env=self.environment,
                stdin=subprocess.DEVNULL, start_new_session=True)

    def adb(self, *arguments: str, timeout: int = 120) -> str:
        return run([self.adb_path, "-s", SERIAL, *arguments], env=self.environment,
                   timeout=timeout).stdout

    def wait_for_boot(self, seconds: int) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise CheckFailed(f"the emulator exited: {self.log.read_text(errors='replace')[-2000:]}")
            try:
                if self.adb("shell", "getprop", "sys.boot_completed", timeout=20).strip() == "1":
                    return
            except (CheckFailed, subprocess.TimeoutExpired):
                pass
            time.sleep(3)
        raise CheckFailed(f"the emulator did not boot in {seconds} seconds")

    def wait_until_settled(self, quiet: int = 40, seconds: int = 420) -> None:
        """Wait out the configuration changes of a first boot, each of which can restart an app."""
        deadline = time.monotonic() + seconds
        last, since = None, time.monotonic()
        while time.monotonic() < deadline:
            number = configuration_number(self.adb("shell", "dumpsys", "window"))
            if number != last:
                last, since = number, time.monotonic()
            elif time.monotonic() - since >= quiet:
                return
            time.sleep(3)
        raise CheckFailed(f"the system configuration kept changing for {seconds} seconds")

    def screen(self) -> Screen:
        result = subprocess.run([str(self.adb_path), "-s", SERIAL, "exec-out", "screencap"],
                                env=self.environment, capture_output=True, timeout=60, check=True)
        return Screen(result.stdout)

    def stop(self) -> None:
        """Ask the emulator to exit, then end its own process group if it will not."""
        if self.process.poll() is None:
            subprocess.run([str(self.adb_path), "-s", SERIAL, "emu", "kill"], env=self.environment,
                           capture_output=True, timeout=30, check=False)
            try:
                self.process.wait(60)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(30)
        subprocess.run([str(self.adb_path), "kill-server"], env=self.environment,
                       capture_output=True, timeout=30, check=False)


class Session:
    """The running app, read through its log."""

    def __init__(self, emulator: Emulator, work: Path) -> None:
        self.emulator, self.work = emulator, work
        self.shots = 0

    def lines(self) -> list[str]:
        text = self.emulator.adb("logcat", "-d", "-v", "raw", "-s", "VellumTest:I")
        return [line for line in text.splitlines() if not line.startswith("-----")]

    def wait(self, prefix: str, count: int = 1, seconds: int = 60) -> str:
        """The `count`th line that starts with `prefix`. An error line ends the wait."""
        deadline = time.monotonic() + seconds
        while True:
            lines = self.lines()
            errors = [line for line in lines if line.startswith("error ")]
            if errors:
                raise CheckFailed(f"the app reported: {errors[0]}")
            if sum(line.startswith("libraries ") for line in lines) > 1:
                raise CheckFailed("Android restarted the activity during the run")
            matches = [line for line in lines if line.startswith(prefix + " ")]
            if len(matches) >= count:
                return matches[count - 1]
            if time.monotonic() >= deadline:
                raise CheckFailed(f"no {prefix!r} line number {count} in {seconds} seconds; "
                                  f"the app logged: {lines[-10:]}")
            time.sleep(1)

    def newest(self, prefix: str, at_least: int) -> str:
        """The last line that starts with `prefix`, once `at_least` of them have come."""
        self.wait(prefix, at_least)
        return [line for line in self.lines() if line.startswith(prefix + " ")][-1]

    def count(self, prefix: str) -> int:
        return sum(line.startswith(prefix + " ") for line in self.lines())

    def start(self, *extras: str, activity: str = "MainActivity") -> None:
        self.emulator.adb("shell", "am", "start", "-W", "-n", f"{PACKAGE}/.{activity}", *extras)

    def restart(self, *extras: str, activity: str = "MainActivity") -> None:
        """Start a new process with an empty log."""
        self.emulator.adb("shell", "am", "force-stop", PACKAGE)
        self.emulator.adb("logcat", "-c")
        self.start(*extras, activity=activity)

    def check_survived(self, pid: str) -> None:
        if self.pid() != pid:
            raise CheckFailed("the app was restarted during the run")
        crashes = self.emulator.adb("logcat", "-d", "-b", "crash").strip()
        if any(not line.startswith("-----") for line in crashes.splitlines()):
            raise CheckFailed(f"the crash log is not empty:\n{crashes[-2000:]}")

    def pid(self) -> str:
        return self.emulator.adb("shell", "pidof", PACKAGE).strip()

    def shot(self, name: str) -> Screen:
        time.sleep(1)  # the compositor may be one frame behind the present
        screen = self.emulator.screen()
        self.shots += 1
        screen.save(self.work / f"{self.shots:02}-{name}.png")
        return screen

    def tap(self, point: tuple[float, float]) -> str:
        before = self.count("touch")
        self.emulator.adb("shell", "input", "tap", str(int(point[0])), str(int(point[1])))
        return self.wait("touch", before + 1)


def check_app(session: Session) -> dict[str, object]:
    """Every runtime check, in order. The result records what was observed."""
    adb = session.emulator.adb
    evidence: dict[str, object] = {}
    session.start()
    evidence["jni_onload"] = session.wait("jni-onload")
    session.wait("libraries")
    expect_fields(session.wait("hooks before"), assets="0", data_dir="empty", permission="pending")
    expect_fields(session.wait("hooks after"), assets="1", data_dir="set", permission="granted")
    expect_fields(session.wait("prepare"), ok="true")
    expect_fields(session.wait("sdk-surface"), created="true")
    expect_fields(session.wait("loop"), backend="AChoreographer", running="1")
    evidence["gpu"] = expect_fields(session.wait("gpu"), available="1", native="1", fallback="0",
                                    backend="Vulkan")
    pid = session.pid()

    def settled(number: int, name: str, button: tuple[int, int, int]) -> Layout:
        """A finished burst, an idle loop and the right pixels, after the numberth layout."""
        layout = Layout(session.wait("layout", number))
        # The idle line follows the burst of this size. A size that lasted only a moment
        # may have finished a burst of its own, so only the newest one counts.
        idle = session.wait("idle", number)
        expect_fields(session.newest("burst", number), requested="30", frames="30", presented="1",
                      gpu_time="0")
        expect_fields(idle, frames="0")
        evidence[name] = check_scene(session.shot(name), layout, button)
        return layout

    layout = settled(1, "portrait", GREY)

    # Touch: a hit recolours the button, a miss does not, and a swipe reports its moves.
    expect_fields(session.tap(layout.fraction(0.1, 0.1)), hit="top-left", pressed="0")
    check_scene(session.shot("tap-outside"), layout, GREY)
    expect_fields(session.tap(layout.card(120, 40)), hit="card", pressed="0")
    expect_fields(session.tap(layout.card(120, 250)), hit="card", pressed="1")
    check_scene(session.shot("tap-button"), layout, MAGENTA)
    before = session.count("touch")
    start, end = layout.fraction(0.1, 0.1), layout.fraction(0.1, 0.9)
    adb("shell", "input", "swipe", *(str(int(v)) for v in (*start, *end)), "400")
    swipe = expect_fields(session.wait("touch", before + 1), hit="bottom-left", pressed="1")
    if int(swipe["moves"]) < 3:
        raise CheckFailed(f"a swipe reported {swipe['moves']} moves")
    evidence["swipe_moves"] = int(swipe["moves"])

    # Pause: the window goes away, no frame runs, and the same process draws again.
    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    paused = fields(session.wait("paused"))
    destroyed = fields(session.wait("surface destroyed"))
    if near(session.shot("home").at(*layout.fraction(0.1, 0.1)), (255, 0, 0)):
        raise CheckFailed("the app is still on screen after HOME")
    session.start()
    resumed = fields(session.wait("resumed", 2))
    if not paused["frames"] == destroyed["frames"] == resumed["frames"]:
        raise CheckFailed(f"frames ran while paused: {paused}, {destroyed}, {resumed}")
    settled(2, "after-resume", MAGENTA)

    # Rotate: the surface resizes in place, and touch still finds the button.
    adb("shell", "settings", "put", "system", "accelerometer_rotation", "0")
    adb("shell", "settings", "put", "system", "user_rotation", "1")
    layout = settled(3, "landscape", MAGENTA)
    if layout.width <= layout.height:
        raise CheckFailed(f"rotation left a {layout.width}x{layout.height} view")
    expect_fields(session.tap(layout.card(120, 250)), hit="card", pressed="0")
    check_scene(session.shot("landscape-tap"), layout, GREY)
    adb("shell", "settings", "put", "system", "user_rotation", "0")
    settled(4, "portrait-again", GREY)

    session.check_survived(pid)
    return evidence


def check_host_pixels(line: str, layout: Layout) -> None:
    """The host's own readback has the surface's size and the four colours."""
    values = expect_fields(line, width=str(layout.width), height=str(layout.height))
    colours = [tuple(map(int, colour.split(","))) for colour in values["colours"].split(";")]
    if len(colours) != 4 or not all(map(near, colours, QUADRANTS.values())):
        raise CheckFailed(f"the host drew {colours}, not {list(QUADRANTS.values())}")


def check_window_host(session: Session) -> dict[str, object]:
    """The SDK's own window host, through every way its surface can come and go."""
    adb = session.emulator.adb
    activity = "HostActivity"
    session.restart(activity=activity)
    expect_fields(session.wait("host-install"), early="0", editor="0", first="1", second="1")
    expect_fields(session.wait("host-surface"), tree="0", attached="0")
    expect_fields(session.wait("host-tree"), surface_first="1", attached="1")
    pid = session.pid()
    checked: list[str] = []

    def settled(layouts: int, name: str) -> Layout:
        checked.append(name)
        layout = Layout(session.wait("layout", layouts))
        expect_fields(session.wait("host-idle", len(checked)), paints="0", drawn="true")
        check_host_pixels(session.wait("host-pixels", len(checked)), layout)
        screen = session.shot(f"host-{name}")
        for (x, y), colour in QUADRANTS.items():
            expect_colour(screen, f"{name} quadrant", layout.fraction(x, y), colour)
        return layout

    settled(1, "surface-before-tree")
    refused = adb("logcat", "-d", "-v", "raw", "-s", "Vellum:E")
    for message in ("no Android window host is installed", "no plug-in editor host on Android"):
        if message not in refused:
            raise CheckFailed(f"logcat has no Vellum error saying {message!r}")

    session.start("--es", "step", "drop", activity=activity)
    expect_fields(session.wait("host-dropped"), attached_in_paint="0", submitted="0",
                  reattached="1")
    settled(1, "destroyed-while-painting")
    session.start("--es", "step", "recreate", activity=activity)
    settled(1, "replaced-host")

    session.start("--es", "step", "animate", activity=activity)
    time.sleep(4)
    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    paused = fields(session.wait("host-destroyed"))["paints"]
    drawn = int(paused) - 3
    if drawn < 30:
        raise CheckFailed(f"an animating host painted only {drawn} times in four seconds")
    time.sleep(1)
    session.start(activity=activity)
    resumed = fields(session.wait("host-resumed", session.count("host-paused") + 1))["paints"]
    if resumed != paused:
        raise CheckFailed(f"the host painted while paused: {paused} became {resumed}")
    settled(2, "paused-while-animating")

    adb("shell", "settings", "put", "system", "user_rotation", "1")
    layout = settled(3, "landscape")
    if layout.width <= layout.height:
        raise CheckFailed(f"rotation left a {layout.width}x{layout.height} view")
    adb("shell", "settings", "put", "system", "user_rotation", "0")
    layout = settled(4, "portrait-again")

    # The host starts a lost GPU again by itself, but only three times in a row.
    session.start("--es", "step", "lose-gpu", activity=activity)
    settled(4, "gpu-lost")
    # One lost only after it showed a frame, as when a drawing hangs it, counts too. The
    # four are the first GPU and three more, and then nothing is drawn to a lost one.
    for count, step in enumerate(("keep-losing-gpu", "keep-losing-shown-gpu"), 1):
        session.start("--es", "step", step, activity=activity)
        expect_fields(session.wait("host-gpu-lost", count), gpus="4", paints="0")
        settled(4, step)

    session.start("--es", "step", "throw", activity=activity)
    settled(4, "throw-while-painting")
    if "painting threw: test paint" not in adb("logcat", "-d", "-v", "raw", "-s", "Vellum:E"):
        raise CheckFailed("logcat does not say that painting threw")
    session.start("--es", "step", "close-in-layout", activity=activity)
    expect_fields(session.wait("host-closed"), viewport="0", attach="0", attached="0", capture="0",
                  captured="0")
    settled(4, "closed-in-layout")
    check_touch(session, activity, layout)
    session.check_survived(pid)
    return {"checked": [*checked, "touch", "main-thread"], "animated_paints": drawn}


def tree_point(layout: Layout, x: float, y: float) -> tuple[float, float]:
    """Where a point of the letterboxed 300 by 300 tree is on the screen."""
    scale = min(layout.width, layout.height) / 300
    return (layout.x + (layout.width - 300 * scale) / 2 + x * scale,
            layout.y + (layout.height - 300 * scale) / 2 + y * scale)


def expect_touch(line: str, pointer: int, x: float, y: float) -> None:
    values = expect_fields(line, id=str(pointer), finger="1")
    actual = (float(values["x"]), float(values["y"]))
    if not all(math.isfinite(a) and abs(a - wanted) <= 2
               for a, wanted in zip(actual, (x, y))):
        raise CheckFailed(f"a touch at {x:.0f},{y:.0f} arrived as: {line}")


def check_touch(session: Session, activity: str, layout: Layout) -> None:
    """Android's own input, two fingers, and a touch the app is sent away from."""
    adb = session.emulator.adb
    session.start("--es", "step", "touch", activity=activity)
    session.wait("touch-ready")
    expect_fields(session.wait("main-thread"), delayed="0", main="1", elsewhere="0", posted="1",
                  ran="1")
    late = expect_fields(session.wait("main-thread", 2), delayed="1", main="1")
    if not 300 <= int(late["ms"]) < 3000:
        raise CheckFailed(f"work due after 300 ms ran after {late['ms']} ms")
    time.sleep(1)

    def screen(x: float, y: float) -> list[str]:
        return [str(round(value)) for value in tree_point(layout, x, y)]

    adb("shell", "input", "tap", *screen(75, 225))
    expect_touch(session.wait("touch-press"), 0, 75, 225)
    expect_touch(session.wait("touch-release"), 0, 75, 225)
    session.wait("touch-click")

    adb("shell", "input", "swipe", *screen(75, 75), *screen(225, 150), "400")
    expect_touch(session.wait("touch-press", 2), 0, 75, 75)
    expect_touch(session.wait("touch-release", 2), 0, 225, 150)
    drags = session.count("touch-drag")
    if drags < 3:
        raise CheckFailed(f"a swipe moved only {drags} times")

    def fraction(at: float) -> tuple[float, float]:
        scale = min(layout.width, layout.height) / 300
        return tuple(150 + (at - 0.5) * size / scale for size in (layout.width, layout.height))

    session.start("--es", "step", "two-fingers", activity=activity)
    expect_touch(session.wait("touch-cancel"), 1, *fraction(0.7))
    expect_touch(session.wait("touch-press", 3), 0, *fraction(0.4))
    expect_touch(session.wait("touch-press", 4), 1, *fraction(0.6))
    expect_touch(session.wait("touch-drag", drags + 1), 1, *fraction(0.7))
    expect_touch(session.wait("touch-release", 3), 0, *fraction(0.4))

    session.start("--es", "step", "hide", activity=activity)
    expect_fields(session.wait("host-hidden"), paints="0")
    expect_touch(session.wait("touch-cancel", 2), 0, *fraction(0.5))

    layouts = session.count("layout")
    session.start("--es", "step", "lose-surface", activity=activity)
    expect_touch(session.wait("touch-cancel", 3), 0, *fraction(0.5))
    session.wait("layout", layouts + 1)
    expect_fields(session.wait("host-idle", session.count("host-pixels") + 1), paints="0",
                  drawn="true")
    shown = session.shot("host-surface-lost")
    for (x, y), colour in QUADRANTS.items():
        expect_colour(shown, "surface-lost quadrant", tree_point(layout, 300 * x, 300 * y), colour)

    # A finger held while the host gets another surface clicks nothing when it lifts.
    clicks = session.count("touch-click")
    session.start("--es", "step", "swap-surface", activity=activity)
    expect_fields(session.wait("host-swapped"), attached="1", back="1")
    expect_touch(session.wait("touch-cancel", 4), 0, *fraction(0.5))

    session.start("--es", "step", "hold", activity=activity)
    session.wait("touch-press", 8)
    adb("shell", "input", "keyevent", "KEYCODE_HOME")
    expect_touch(session.wait("touch-cancel", 5), 0, *fraction(0.5))
    counts = {name: session.count(f"touch-{name}")
              for name in ("press", "drag", "release", "cancel", "click")}
    if counts != {"press": 8, "drag": drags + 1, "release": 3, "cancel": 5, "click": clicks}:
        raise CheckFailed(f"touches did not end as expected: {counts}")


def check_wrong_colour_fails(session: Session) -> str:
    """The same pixel check must refuse a scene drawn with one wrong quadrant."""
    session.restart("--ez", "wrong_colour", "true")
    layout = Layout(session.wait("layout"))
    session.wait("burst")
    screen = session.shot("wrong-colour")
    altered = {**QUADRANTS, (0.1, 0.1): (0, 255, 255)}
    check_scene(screen, layout, GREY, altered)
    try:
        check_scene(screen, layout, GREY)
    except CheckFailed as error:
        if "quadrant" in str(error):
            return str(error)
        raise
    raise CheckFailed("the pixel check accepted a wrong colour")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True, help="the archive's expected digest")
    parser.add_argument("--work-directory", type=Path, required=True,
                        help="new directory outside the source checkout")
    parser.add_argument("--android-sdk", type=Path, required=True)
    parser.add_argument("--ndk", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, required=True)
    parser.add_argument("--build-tools", default="36.1.0")
    parser.add_argument("--platform", default="android-35")
    parser.add_argument("--abi", choices=sorted(ARCHITECTURES), default="arm64-v8a",
                        help="the archive's ABI, which this computer must run natively")
    parser.add_argument("--system-image", help="an installed image of that ABI")
    parser.add_argument("--gpu", choices=("host", "swiftshader_indirect"), default="host")
    parser.add_argument("--build-only", action="store_true")
    args = parser.parse_args()
    image = args.system_image or IMAGE.format(abi=args.abi)
    if image.split(";")[-1] != args.abi:
        parser.error(f"{image} is not an {args.abi} image")
    work = args.work_directory.resolve()
    if work.is_relative_to(ROOT):
        parser.error("the work directory must be outside the source checkout")
    args.build_tools = args.android_sdk / "build-tools" / args.build_tools
    args.platform = args.android_sdk / "platforms" / args.platform
    work.mkdir(parents=True)

    receipt: dict[str, object] = {"archive": args.archive.name, "sha256": args.sha256,
                                  "gpu_mode": args.gpu, "result": "failed"}
    emulator = None
    try:
        prefix = unpack(args.archive, args.sha256, work / "sdk")
        apk = build_apk(args, prefix, work)
        receipt["apk_built"] = True
        if args.build_only:
            receipt["result"] = "built"
            return 0
        emulator = Emulator(args.android_sdk, work, args.gpu, image)
        emulator.wait_for_boot(420)
        receipt["system_image"] = emulator.adb("shell", "getprop", "ro.build.fingerprint").strip()
        (work / "vulkan.json").write_text(emulator.adb("shell", "cmd", "gpu", "vkjson"))
        emulator.adb("install", "--no-streaming", str(apk), timeout=300)
        emulator.wait_until_settled()
        # Google's own apps can log enough to push this app's lines out of the default buffer.
        emulator.adb("logcat", "-G", "16M")
        session = Session(emulator, work)
        receipt["checks"] = check_app(session)
        (work / "app.log").write_text(emulator.adb("logcat", "-d"))
        receipt["window_host"] = check_window_host(session)
        (work / "host.log").write_text(emulator.adb("logcat", "-d"))
        receipt["wrong_colour_refused"] = check_wrong_colour_fails(session)
        receipt["result"] = "passed"
        return 0
    except (CheckFailed, subprocess.SubprocessError, OSError) as error:
        receipt["error"] = str(error)
        print(f"FAILED: {error}", file=sys.stderr)
        return 1
    finally:
        if emulator is not None:
            if receipt["result"] != "passed" and emulator.process.poll() is None:
                try:
                    (work / "failure.log").write_text(emulator.adb("logcat", "-d"))
                    emulator.screen().save(work / "failure.png")
                except (CheckFailed, subprocess.SubprocessError, OSError) as error:
                    print(f"no failure log: {error}", file=sys.stderr)
            emulator.stop()
        (work / "result.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    sys.exit(main())
