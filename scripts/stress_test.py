#!/usr/bin/env python3
"""Run one ctest selection many times under CPU load and count failures.

    scripts/stress_test.py --build-dir build-gpu --regex '^vellum\\.framework\\.foo$' \\
        --iterations 200 [--load 8] [--log-dir DIR] [--keep-all] [--timeout S] \\
        [--budget-seconds S] \\
        [--ctest PATH]

A timing-sensitive test that passes on a quiet machine can still fail on a
loaded gate VM. This runs the selected tests `--iterations` times while
`--load` busy-loop processes compete for the CPU, and prints how many runs
passed, how many failed, and each distinct failing check line
(`file:line: CHECK(...) failed`) with its count. The full output of every
failing run goes to `--log-dir` (default: a `stress-test` directory in the
build directory), whose `run-*.log` files from an earlier invocation are
removed first; `--keep-all` runs ctest verbosely and keeps every run's
output, for reading what passing runs printed. A run that takes longer than
`--timeout` seconds is stopped and counted as a failure, so one hung run
cannot stall the rest.

Run it where the flake shows: on a host or gate VM with a configured build of
the test. To show a fix holds, run it on the old test first and record a
non-zero failure count, then on the fixed one; a zero with no failing
baseline says nothing about the fix.

`--budget-seconds` bounds the whole run: when the runs so far have used it up
and runs remain, it stops and reports "stress budget exceeded" with how many
runs it completed, rather than leaving a caller's timeout to kill it. With
`--min-iterations N`, a budget that ran out after at least N runs, none of them
failing, is a pass: a slow test gets as many runs as fit, and fails only when
fewer than N do.

Exit status: 0 when every run passed, 1 when any run failed, 2 when the
arguments are wrong or the regex selects no test (a selection that runs
nothing must not read as a pass), 3 when the budget ran out before every run
finished (or, with --min-iterations, before that many) and none had failed.
"""

from __future__ import annotations

import argparse
import collections
import multiprocessing
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

CHECK_LINE = re.compile(r"[^\s:]+:\d+: CHECK\(.*\) failed")


def busy() -> None:
    while True:
        pass


# A run cut off by the budget still counts as a hang once it has run this much
# longer than the slowest clean run (and at least --hang-floor seconds).
HANG_FACTOR = 5


SKIPPED = re.compile(r"\*\*\*Skipped|\bNot Run\b|\(Skipped\)")


def count_selected(ctest: str, build_dir: Path, regex: str) -> int:
    result = subprocess.run([ctest, "--test-dir", str(build_dir), "-N", "-R", regex],
                            capture_output=True, text=True)
    if result.returncode != 0:
        return 0
    match = re.search(r"Total Tests:\s*(\d+)", result.stdout)
    return int(match.group(1)) if match else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--build-dir", required=True, type=Path)
    parser.add_argument("--regex", required=True, help="ctest -R selection")
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--load", type=int, default=os.cpu_count() or 4,
                        help="busy-loop processes to run alongside (0 for none)")
    parser.add_argument("--budget-seconds", type=float,
                        help="stop and fail once the runs have taken this long")
    parser.add_argument("--min-iterations", type=int,
                        help="with --budget-seconds: pass once this many runs finished cleanly")
    parser.add_argument("--log-dir", type=Path)
    parser.add_argument("--keep-all", action="store_true",
                        help="run ctest -V and keep every run's output, not only failures")
    parser.add_argument("--timeout", type=float, default=600,
                        help="seconds one run may take before it counts as failed")
    parser.add_argument("--hang-floor", type=float, default=60,
                        help="with --budget-seconds: a run the budget cuts off counts as a hang "
                             "(failed) once it has run at least this long and %dx the slowest "
                             "clean run" % HANG_FACTOR)
    parser.add_argument("--ctest", default="ctest")
    args = parser.parse_args(argv)
    if (args.iterations < 1 or args.load < 0 or args.timeout <= 0
            or (args.budget_seconds is not None and args.budget_seconds <= 0)
            or (args.min_iterations is not None
                and (args.budget_seconds is None
                     or not 1 <= args.min_iterations <= args.iterations))):
        print("stress_test: --iterations must be >= 1, --load >= 0, --timeout and "
              "--budget-seconds > 0, and --min-iterations needs --budget-seconds and "
              "1..--iterations", file=sys.stderr)
        return 2

    selected = count_selected(args.ctest, args.build_dir, args.regex)
    if selected == 0:
        print(f"stress_test: '{args.regex}' selects no test in {args.build_dir}",
              file=sys.stderr)
        return 2
    log_dir = args.log_dir or args.build_dir / "stress-test"
    log_dir.mkdir(parents=True, exist_ok=True)
    for stale in log_dir.glob("run-*.log"):
        stale.unlink()

    burners = [multiprocessing.Process(target=busy, daemon=True) for _ in range(args.load)]
    for burner in burners:
        burner.start()
    passed = failed = 0
    over_budget = False
    checks: collections.Counter[str] = collections.Counter()
    slowest = 0.0
    started = time.monotonic()
    try:
        for i in range(1, args.iterations + 1):
            # A run may take its own timeout, but no more than what is left of
            # the budget; one cut short by the budget is not counted.
            limit = args.timeout
            if args.budget_seconds is not None:
                left = args.budget_seconds - (time.monotonic() - started)
                if left <= 0:
                    over_budget = True
                    break
                limit = min(limit, left)
            # ctest runs in its own process group, so a timeout stops the test
            # it launched as well, not only ctest.
            run_started = time.monotonic()
            run = subprocess.Popen(
                [args.ctest, "--test-dir", str(args.build_dir), "-R", args.regex,
                 "-V" if args.keep_all else "--output-on-failure"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                start_new_session=True)
            try:
                stdout, stderr = run.communicate(timeout=limit)
                returncode = run.returncode
                output = stdout + stderr
                slowest = max(slowest, time.monotonic() - run_started)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(run.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError:
                    # A restricted host can reject killing the process group.
                    # Kill the ctest process directly before reaping it.
                    try:
                        run.kill()
                    except ProcessLookupError:
                        pass
                    except OSError:
                        pass
                try:
                    stdout, stderr = run.communicate()
                except (OSError, subprocess.TimeoutExpired) as error:
                    # A pipe can close or time out while the process is being
                    # reaped. Preserve any output already collected and wait
                    # for the child so every timed-out run is accounted for.
                    stdout = getattr(error, "stdout", None) or ""
                    stderr = getattr(error, "stderr", None) or ""
                    if isinstance(stdout, bytes):
                        stdout = stdout.decode(errors="replace")
                    if isinstance(stderr, bytes):
                        stderr = stderr.decode(errors="replace")
                    try:
                        run.wait()
                    except OSError:
                        pass
                run_took = time.monotonic() - run_started
                # A run the budget cut short is discarded only if it had not yet
                # run implausibly long; one that outlasted HANG_FACTOR times the
                # slowest clean run (or --hang-floor s) hung, and counts as failed.
                if limit < args.timeout and run_took < max(args.hang_floor, HANG_FACTOR * slowest):
                    over_budget = True
                    break
                timed_out = f"run timed out after {min(limit, args.timeout):g} s"
                output = stdout + stderr + f"\nstress_test: {timed_out}\n"
                returncode = None
            if args.keep_all:
                (log_dir / f"run-{i:04d}.log").write_text(output)
            if returncode == 0 and SKIPPED.search(output):
                # ctest exits 0 for a skipped test; the body never ran.
                returncode = None
                timed_out = "run skipped: ctest did not execute the test"
            if returncode == 0:
                passed += 1
                continue
            failed += 1
            (log_dir / f"run-{i:04d}.log").write_text(output)
            seen = {m.group(0).rsplit("/", 1)[-1] for m in CHECK_LINE.finditer(output)}
            if returncode is None:
                seen.add(timed_out)
            checks.update(seen or {"(no CHECK line; see the run's log)"})
    finally:
        for burner in burners:
            burner.terminate()
        for burner in burners:
            burner.join()

    elapsed = time.monotonic() - started
    print(f"stress_test: {passed} passed, {failed} failed of {args.iterations} runs "
          f"({selected} test(s) each, load {args.load}, {elapsed:.0f} s)")
    enough = args.min_iterations is not None and passed + failed >= args.min_iterations
    if over_budget and enough:
        print(f"stress_test: the budget ({args.budget_seconds:.0f} s) allowed {passed + failed} of "
              f"{args.iterations} runs, at least the {args.min_iterations} required")
    elif over_budget:
        print(f"stress_test: stress budget exceeded: {passed + failed} of {args.iterations} runs "
              f"finished in {elapsed:.0f} s (budget {args.budget_seconds:.0f} s)")
    for line, count in checks.most_common():
        print(f"  {count:4d}  {line}")
    if failed:
        print(f"stress_test: failing runs' output is in {log_dir}")
        return 1
    return 3 if over_budget and not enough else 0


if __name__ == "__main__":
    sys.exit(main())
