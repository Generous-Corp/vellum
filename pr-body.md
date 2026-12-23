# Linux ARM64 workflow cutover

Use self-hosted Linux ARM64 labels by default for the optional SDK producer and validator. The repository variable remains an override, and no repository settings or variables changed.

Split Linux ARM64 validation from the required SDK validation matrix so an offline optional runner cannot hold the required finalizer. Linux decision upload and restore failures are tolerated when Linux is omitted. Digest, binding, trust, renderer, and Sigstore checks remain unchanged.

Restored the empty-artifact-listing regression and added expired and malformed decision-listing coverage.

`linux.yml` on `main` still has its hosted ARM64 fallback. That workflow is outside this change.

Applied lane lessons by checking the exact inherited merge, keeping the change isolated to workflow selectors, validation wiring, and focused tests, and recording the host-only browser check in `NEEDS-LEAD.md`.
