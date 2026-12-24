import re, sys
from pathlib import Path

SHIPPED_TEST_SETTINGS = {"VELLUM_TEST_OFFSCREEN", "VELLUM_TEST_SHOW_WINDOWS"}


class ArtifactError(Exception):
    pass


def check_test_settings(payload: Path) -> None:
    """Refuse a payload that names a test setting other than the two that ship on purpose.

    A setting that makes the SDK fail or skip work belongs to test builds alone: anyone who
    can set the environment of a process that uses the SDK could turn it on.
    """
    found: dict[str, str] = {}
    for path in sorted(item for item in payload.rglob("*") if item.is_file()):
        for name in set(re.findall(rb"VELLUM_TEST_[A-Z0-9_]*", path.read_bytes())):
            found.setdefault(name.decode(), path.relative_to(payload).as_posix())
    if extra := sorted((n, p) for n, p in found.items() if n not in SHIPPED_TEST_SETTINGS):
        raise ArtifactError("the SDK names test settings that must not ship: " +
                            ", ".join(f"{name} in {path}" for name, path in extra))


tree = Path(sys.argv[1])
files = [p for p in tree.rglob("*") if p.is_file()]
print(len(files), "files,", sorted(p.name for p in files if p.suffix in (".dll", ".lib")))
check_test_settings(tree)
print("no test setting that must not ship")
