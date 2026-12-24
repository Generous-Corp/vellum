"""Throwaway. Run every ctest test that is not a Python script; list failures and skips."""
import json, re, subprocess, sys, xml.etree.ElementTree as ET
build, config = sys.argv[1], sys.argv[2]
tests = json.loads(subprocess.run(["ctest", "--test-dir", build, "-C", config, "--show-only=json-v1"],
                                  capture_output=True, text=True, encoding="utf-8", check=True).stdout)["tests"]
def python(test):
    command = (test.get("command") or [""])[0].replace("\\", "/")
    return "python" in command.rsplit("/", 1)[-1].lower()
def slow(test):
    return any(p["name"] == "LABELS" and "slow" in p["value"] for p in test.get("properties", []))
no_command = [t["name"] for t in tests if not t.get("command")]
names = [t for t in tests if not python(t)]
print(f"::notice::{len(names)} of {len(tests)} tests are not Python scripts; {len(no_command)} have no program")
if len(names) < 20:
    sys.exit("::error::too few tests registered")
failed, skipped, ran = [], [], 0
for label, group, limit in (("fast", [t for t in names if not slow(t)], "300"),
                            ("slow", [t for t in names if slow(t)], "1500")):
    if not group:
        continue
    report = f"{build}/rehearsal-{label}.xml"
    regex = "^(" + "|".join(re.escape(t["name"]) for t in group) + ")$"
    subprocess.run(["ctest", "--test-dir", build, "-C", config, "--output-on-failure", "--timeout", limit,
                    "-R", regex, "--output-junit", __import__("os").path.abspath(report)])
    for case in ET.parse(report).getroot().iter("testcase"):
        ran += 1
        if case.get("status") == "fail":
            failed.append(case.get("name"))
        elif case.get("status") != "run":
            skipped.append(f'{case.get("name")} ({case.get("status")})')
print(f"RESULT ran={ran} failed={len(failed)} not-run={len(skipped)}")
for name in failed:
    print("RESULT FAILED", name)
for name in skipped:
    print("RESULT NOT-RUN", name)
sys.exit(bool(failed))
