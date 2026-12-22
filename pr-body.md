The SDK release finalizer now accepts Android producer legs without weakening renderer or installed SDK validation. Each Android ABI binds to its own `renderer-lock.json` archive digest, and the finalizer verifies Android platform evidence against that same lock row before publication. iOS and desktop checks keep their existing behavior.

Tests cover both Android ABIs, wrong or malformed digests, missing or duplicate producer jobs, source run and attempt mismatches, and platform-specific lock rows. The existing no-Android matrix selection test still passes unchanged. Focused release, evidence-retention, renderer-evidence, and workflow-policy suites pass.

The configured repository gate is ready for a host run. In this sandbox it could not create its fallback work directory, so no push or PR was attempted.

After this change and the Android producer PR land, no additional Vellum code change is expected for a v0.2.12 release. A release can still fail if its exact tagged producer run, renderer evidence, installed validation receipt, or other existing release gates are incomplete or mismatched.

Lane lessons applied: fail-closed input handling, real paginated job response shape, no unbounded retries or API writes, fixed identifiers, small reviewable patch, and commit-before-handoff.

🤖 Generated with [Claude Code](https://claude.com/claude-code)
