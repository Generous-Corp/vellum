# Off-gate lane reporting

A lane that runs nightly, after merge or by manual dispatch is off the required gate, so a red run blocks nobody and is easy to miss. Every such lane calls `.github/workflows/offgate-report.yml` from a last job:

```yaml
offgate-report:
  needs: [lane-job]
  if: always()
  permissions:
    contents: read
    issues: write
  uses: ./.github/workflows/offgate-report.yml
  with:
    lane: lane-name
    severity: advisory   # main-broken | release | advisory
    platform: macos      # macos | linux | windows | any
    conclusion: ${{ needs.lane-job.result }}
```

`scripts/offgate_report.py` keeps one open issue per lane, titled `off-gate red: <lane>` and labelled `ci-offgate` and `severity:<level>` (plus `PARKED/<platform>` for a Linux or Windows lane).

- A red, cancelled, startup_failure or timed_out run opens the issue, or comments on it with the run link, head sha and first failing step. It never opens a second one.
- The next green run comments and closes the issue.
- A skipped run writes nothing.

The report cannot block anything. The job is never a required check, holds only `issues: write` and `contents: read`, runs its script with `continue-on-error`, and treats a failed GitHub write as a warning. It writes only when `report_issue` is true and the ref is `refs/heads/main`, so a dispatch on a branch or a fork pull request never touches main's issue.

`scripts/offgate-lanes.json` records each lane's workflow, job, severity and `max_hours`, the longest it may go between runs on main (`null` for a lane run only by hand). `offgate-heartbeat.yml` reads it every six hours and reports a lane that has gone quiet, which catches a disabled schedule or a workflow GitHub refused to start (such a run has no jobs, so its own report never runs).

To check the issue logic without GitHub, run `python3 scripts/offgate_report.py plan <recorded.json>`; `scripts/fixtures/offgate/` holds the recorded cases the tests use.
