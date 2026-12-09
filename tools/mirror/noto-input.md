# Linux Noto Color Emoji input

The Linux x64 and arm64 canvas closures share one pinned font input.
`noto-input.json` binds its immutable HTTPS source, byte count, SHA256, Pulp
revision and generated header/source digests. The binary stays outside Git.
The ports ledger supplies the corresponding canvas implementation only on
these two platforms and only when the closure enables the Noto target.

Prepare the cache explicitly before configuring an enabled closure:

```sh
python3 tools/mirror/noto_input.py prepare --deps-dir /absolute/dependency/cache
```

Set `VELLUM_MIRROR_DEPS_DIR` to that directory when configuring. Preparation
uses the existing retry helper, verifies the download in a unique temporary
directory, then publishes it atomically. A populated cache is verified without
network access. A corrupt cache is refused; remove the corrupt font file and
prepare again. Planning never downloads this input.

The shared retry helper follows redirects, including redirects away from HTTPS.
The declared acquisition URL is the immutable HTTPS raw URL in the lock; every
accepted download must still match its size and digest. A Noto-only redirect
policy requires a per-call transport hook in that helper and remains separate
work. For offline use, place the pinned font at
`<deps-dir>/noto-color-emoji/<sha256>/NotoColorEmoji.ttf` as a regular file with
one link, then run preparation to verify it without network access.

Planning checks the platform, source revision, feature, target, namespace,
logical input and both generated rows. Each generation reads and verifies a
snapshot before invoking the transferred encoder. Configure and incremental
builds check both generated digests. Generation publishes checked outputs
without changing identical regular files. Linked output entries are replaced.
Cache reads reject links and non-regular files, check descriptor size before a
bounded read, and verify the resulting snapshot digest. The installed license
contains the supplied Google copyright notice and the complete SIL OFL 1.1 text.

Run source-only qualification with authenticated export fixtures installed
outside the checkout. The evidence directory contains each architecture's ZIP
and `provenance/framework/platforms/linux-{x64,arm64}` record and manifests.
The test creates its index only in a temporary fixture:

```sh
VELLUM_NOTO_EVIDENCE=/absolute/evidence \
VELLUM_NOTO_TEST_DEPS=/absolute/dependency/cache \
python3 -B tools/mirror/test_noto_input.py -v
python3 -B tools/mirror/test_mirror_package.py -q
python3 -B tools/mirror/test_retrying_download.py -q
python3 -B tools/mirror/test_framework_ports.py -q
```

The genuine-input tests require both environment variables in a standalone
checkout; they report a skip when evidence or the prepared cache is unavailable.
They authenticate both ZIPs and all manifests, then prove the shared source and
header rows without compiling. Native Linux qualification, other missing
closure sources and renderer dependencies remain separate. This input does
not register platform records or change platform activation.
