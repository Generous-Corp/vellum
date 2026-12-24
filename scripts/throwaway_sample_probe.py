"""Throwaway: run the sample and the mirror consumer against an SDK built earlier."""

import json
import shutil
import subprocess
import sys
import tarfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import sdk_installed_consumer as consumer  # noqa: E402

platform, archive, receipt, work = sys.argv[1], *map(Path, sys.argv[2:5])
work.mkdir()
with tarfile.open(archive) as package:
    package.extractall(work / "extracted", filter="data")
sdk = work / "extracted/sdk"
images = consumer.runtime_images((sdk / consumer.RUNTIME_IMAGES_MANIFEST).read_bytes(), platform)
environment = consumer.runtime_search_environment(sdk, images.values())
for parent in work.resolve().parents:
    assert not (parent / "share/vellum/fonts").exists(), parent
failures = []


def sample(name: str) -> str:
    source, build = work / f"{name}-source", work / f"{name}-build"
    shutil.copytree(ROOT / "apps/minimal-scene", source)
    consumer.run(["cmake", "-S", str(source), "-B", str(build), f"-DCMAKE_PREFIX_PATH={sdk}",
                  "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=FALSE", "-DCMAKE_BUILD_TYPE=Release"], cwd=work)
    consumer.run(["cmake", "--build", str(build), "--config", "Release", "--parallel"], cwd=work)
    program = next(build.rglob("vellum-minimal-scene.exe"))
    print(name, "files beside the program:", sorted(p.relative_to(program.parent).as_posix()
                                                    for p in program.parent.rglob("*") if p.is_file()), flush=True)
    done = subprocess.run([str(program)], cwd=work, env=environment, capture_output=True, text=True, timeout=300)
    print(f"RESULT {name}: exit {done.returncode} stdout={done.stdout!r} stderr={done.stderr!r}", flush=True)
    return "" if done.returncode == 0 else f"exit {done.returncode}: {done.stderr}"


old = sample("package-as-built")
if "font" not in old:
    failures.append(f"control: the unpatched package did not fail for its fonts: {old!r}")

# The new helper, as configure_package_config_file would install it.
config = sdk / "lib/cmake/Vellum/VellumConfig.cmake"
begin, end = "# BEGIN windows-runtime\n", "# END windows-runtime"
block = (ROOT / "cmake/VellumConfig.cmake.in").read_text(encoding="utf-8").split(begin)[1].split(end)[0]
block = block.replace("@PACKAGE_CMAKE_INSTALL_BINDIR@", "${PACKAGE_PREFIX_DIR}/bin")
block = block.replace("@PACKAGE_CMAKE_INSTALL_DATADIR@", "${PACKAGE_PREFIX_DIR}/share")
assert "@" not in block
text = config.read_text(encoding="utf-8")
head, rest = text.split(begin)
config.write_text(head + begin + block + end + rest.split(end)[1], encoding="utf-8")
if new := sample("with-fonts"):
    failures.append(f"with the fonts: {new}")

try:
    mirror = consumer.validate_installed_mirror(
        sdk, work, platform, Path(json.loads(receipt.read_text(encoding="utf-8"))["archive"]))
    inertness = mirror["inertness"]
    print("RESULT mirror consumer:", {key: mirror[key] for key in ("consumer_ran", "consumer_output",
                                                                   "two_providers_refused")})
    print("RESULT inert:", inertness["inert"], inertness["checks"], inertness["evidence"])
    for check, hits in inertness["findings"].items():
        if not inertness["checks"][check]:
            print(f"RESULT {check}: {len(hits)} findings")
            for hit in hits[:400]:
                print("FINDING", hit)
    if not (mirror["consumer_ran"] is True and inertness["inert"] is True
            and mirror["two_providers_refused"] is True):
        failures.append("the release check would refuse this package")
except Exception as error:  # noqa: BLE001 - every result is wanted in one run
    traceback.print_exc()
    failures.append(f"mirror consumer: {str(error)[:300]}")
for failure in failures:
    print("::error::" + failure.replace("\n", " "))
sys.exit(1 if failures else 0)
