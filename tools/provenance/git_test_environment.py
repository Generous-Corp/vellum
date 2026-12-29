"""Shared Git settings for tests that use temporary repositories, and a parallel runner for the slowest ones."""

from __future__ import annotations

import os
import sys


def disable_auto_maintenance() -> None:
    """Keep fixture repositories quiescent before temporary-directory cleanup."""
    count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    settings = {"maintenance.auto": "false", "gc.auto": "0"}
    inherited = set()
    for index in range(count):
        key = os.environ.get(f"GIT_CONFIG_KEY_{index}")
        if key in settings:
            os.environ[f"GIT_CONFIG_VALUE_{index}"] = settings[key]
            inherited.add(key)
    for key, value in settings.items():
        if key in inherited:
            continue
        os.environ[f"GIT_CONFIG_KEY_{count}"] = key
        os.environ[f"GIT_CONFIG_VALUE_{count}"] = value
        count += 1
    os.environ["GIT_CONFIG_COUNT"] = str(count)


disable_auto_maintenance()


HERMETIC_GIT_CONFIG = (
    ("user.name", "t"),
    ("user.email", "t@t"),
    ("init.defaultBranch", "main"),
    ("core.hooksPath", "/dev/null"),
    ("core.fsmonitor", "false"),
    ("core.untrackedCache", "false"),
    ("commit.gpgsign", "false"),
    ("maintenance.auto", "false"),
    ("gc.auto", "0"),
)


def hermetic_git_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """An environment in which Git reads no global or system configuration.

    A runner's own ~/.gitconfig, a system gitconfig, or any inherited GIT_* variable (all are dropped)
    must not change how a fixture repository behaves.
    """
    env = {key: value for key, value in (os.environ if base is None else base).items()
           if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_COUNT=str(len(HERMETIC_GIT_CONFIG)))
    for index, (key, value) in enumerate(HERMETIC_GIT_CONFIG):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


def run_git(root, *args: str, input=None, text: bool = True):
    """Run git in a fixture repository; on failure raise with git's own stderr in the message."""
    import subprocess
    done = subprocess.run(["git", "-C", str(root), *args], input=input, capture_output=True, text=text,
                          env=hermetic_git_env())
    if done.returncode != 0:
        stderr = done.stderr if text else done.stderr.decode(errors="replace")
        raise RuntimeError(f"git {' '.join(args)} failed in {root} (exit {done.returncode}): {stderr.strip()}")
    return done.stdout


MOST_TEST_WORKERS = 4


def worker_count() -> int:
    wanted = os.environ.get("VELLUM_TEST_WORKERS", "")
    if wanted and not (wanted.isascii() and wanted.isdigit() and int(wanted) > 0):
        raise SystemExit("VELLUM_TEST_WORKERS must be a positive whole number")
    return min(int(wanted or MOST_TEST_WORKERS), os.cpu_count() or 1)


def case_names(suite) -> list[str]:
    """Class.test for every case; loading errors keep unittest's own id, which no worker can load."""
    import unittest
    names: list[str] = []
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            names += case_names(item)
        else:
            names.append(item.id().removeprefix(f"{type(item).__module__}."))
    return names


def run_case(name: str) -> tuple[str, int, int, bool, str]:
    """(name, cases run, cases skipped, passed, the report unittest printed) for one case."""
    import io
    import unittest
    module = sys.modules["__mp_main__"]
    report = io.StringIO()
    result = unittest.TextTestRunner(stream=report).run(unittest.defaultTestLoader.loadTestsFromName(name, module))
    return name, result.testsRun, len(result.skipped), result.wasSuccessful(), report.getvalue()


def parallel_unittest_main() -> None:
    """unittest.main() for a script, with its cases spread over a few worker processes.

    Each worker imports the script afresh and runs its cases one at a time, so
    a case shares no Python state, environment or patched module with one that
    runs beside it. Cases that share files outside their own temporary
    directory must not use this. Naming tests or passing any option runs
    unittest as usual, in one process, and so does VELLUM_TEST_WORKERS=1.
    """
    import concurrent.futures
    import multiprocessing
    import time
    import unittest
    workers = worker_count()
    names = case_names(unittest.defaultTestLoader.loadTestsFromModule(sys.modules["__main__"]))
    if len(sys.argv) > 1 or workers == 1 or len(names) < 2:
        unittest.main()
    started = time.monotonic()
    ran = skipped = 0
    failed: list[str] = []
    # "spawn" starts a new interpreter with this one's flags, -I included.
    # A worker that dies raises BrokenProcessPool here, so its cases never pass.
    with concurrent.futures.ProcessPoolExecutor(workers, multiprocessing.get_context("spawn")) as pool:
        for name, count, skips, passed, report in pool.map(run_case, names):
            if passed and count != 1 and not skips:
                passed, report = False, f"{name}: ran {count} cases, not 1\n"
            ran, skipped = ran + count, skipped + skips
            if not passed:
                failed.append(name)
                print(report, file=sys.stderr, flush=True)
    print(f"Ran {ran} tests in {time.monotonic() - started:.3f}s with {workers} workers\n", file=sys.stderr)
    if failed:
        print(f"FAILED ({len(failed)} of {len(names)}): {', '.join(failed)}", file=sys.stderr)
        raise SystemExit(1)
    print(f"OK (skipped={skipped})" if skipped else "OK", file=sys.stderr)
    raise SystemExit(0)
