# Getting started

Install the Vellum SDK, create an app and run it.

## Install the SDK

You need a Mac with Apple silicon on macOS 15.0 or later, Python 3.9 or later,
and [GitHub CLI](https://cli.github.com/) 2.75 or later, signed in with
`gh auth login --hostname github.com` or given `GH_TOKEN`. The SDK bundles its
own Node runtime and build tools. The commands below use `github.com` even if
your terminal defaults to another GitHub host.

Check the machine:

<!-- readme-exec: id=release-prerequisites profile=clean-release -->
```sh
(
  export GH_HOST=github.com &&
  test "$(uname -s)" = Darwin &&
  test "$(uname -m)" = arm64 &&
  test "$(sw_vers -productVersion | awk -F. '{ print $1 }')" -ge 15 &&
  python3 -c 'import sys; assert sys.version_info >= (3, 9)' &&
  command -v gh >/dev/null &&
  gh --version &&
  gh release verify-asset --help >/dev/null &&
  gh auth status --hostname github.com
)
```

The quick start searches up to 100 recent releases, excluding drafts and
prereleases. It installs the first eligible SDK, then creates and runs an app.

<!-- readme-exec: id=release-install-create-run profile=clean-release -->
```sh
vellum_install_dir="${VELLUM_INSTALL_DIR:-$HOME/.local}" &&
case "$vellum_install_dir" in
  *:*) echo "VELLUM_INSTALL_DIR must not contain a colon: it would split PATH" >&2; false ;;
  "~") vellum_install_dir="$HOME" ;;
  "~/"*) vellum_install_dir="$HOME/${vellum_install_dir#\~/}" ;;
  /*) ;;
  *) vellum_install_dir="$PWD/$vellum_install_dir" ;;
esac &&
(
  export GH_HOST=github.com &&
  releases="$(gh release list --repo Generous-Corp/vellum --exclude-drafts \
    --exclude-pre-releases --limit 100 --json tagName)" &&
  tag="$(python3 -I -c '
import json, re, subprocess, sys

for candidate in json.load(sys.stdin):
    tag = candidate["tagName"]
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        continue
    release = json.loads(subprocess.check_output([
        "gh", "api", "--hostname", "github.com",
        f"repos/Generous-Corp/vellum/releases/tags/{tag}",
    ]))
    required = {"install.sh", "install_core.py", "SHA256SUMS",
                f"vellum-sdk-{tag[1:]}-darwin-arm64.tar.gz"}
    assets = {asset["name"] for asset in release["assets"] if asset["state"] == "uploaded"}
    if release["immutable"] is True and required <= assets:
        print(tag)
        break
else:
    sys.exit("No stable Vellum SDK tag found in the release list.")
' <<RELEASES
$releases
RELEASES
)" &&
  bootstrap_dir="$(mktemp -d)" &&
  gh release download "$tag" \
    --repo Generous-Corp/vellum \
    --pattern install.sh \
    --dir "$bootstrap_dir" &&
  gh release verify-asset "$tag" "$bootstrap_dir/install.sh" \
    --repo Generous-Corp/vellum &&
  sh "$bootstrap_dir/install.sh" --version "${tag#v}" \
    --install-dir "$vellum_install_dir" \
    --release-base-url https://github.com/Generous-Corp/vellum/releases/download
) &&
export PATH="$vellum_install_dir/bin:$PATH" &&
(
  vellum --json doctor --require-target macos &&
  app_dir="$(mktemp -d)/vellum-hello" &&
  vellum create "Vellum Hello" --directory "$app_dir" &&
  cd "$app_dir" &&
  vellum run --no-build
)
```

Installation requires a published, immutable SDK release with a
`vMAJOR.MINOR.PATCH` tag and the required assets (`install.sh`, `install_core.py`,
`SHA256SUMS`, and the target SDK archive). The bootstrap runs after verification.
macOS releases provide `darwin-arm64`, `darwin-x64` and `darwin-universal`.
The installer defaults to the host architecture and accepts `--target` to select
one explicitly.
`vellum create` builds and smoke-tests the app before `vellum run` opens it.
To choose a release yourself, follow the
[exact-version install instructions](cli/install-artifact.md#tagged-release-installation).

To link the installed SDK from your own CMake project, see
[use an installed SDK from CMake](build-from-source.md#use-an-installed-sdk-from-cmake).

## Build from source

CMake libraries built from current source target macOS 13.3 or later.
The renderer links one pinned Skia Graphite and Dawn build. The macOS archive
is from release `chrome/m158-attested.2`.
`skia-build-mac-universal-gpu-release.zip` has SHA-256 `598c45fe77d926925c7bc37c1e5e2e3dddfe08fad26f89fb0c3e3be6788f8cba`.

From a clone of this repository, on a Mac with Apple silicon:

<!-- readme-exec: id=source-sdk-build manual=source-build-not-release-quick-start -->
```sh
skia_archive="$(python3 scripts/fetch_pinned_renderer.py)" &&
  cmake -S . -B build-gpu \
    -DCMAKE_BUILD_TYPE=Release \
    -DVELLUM_REQUIRE_GPU=ON \
    -DVELLUM_SKIA_ARCHIVE="$skia_archive" &&
  cmake --build build-gpu --parallel 8 &&
  ctest --test-dir build-gpu --output-on-failure
```

[Build from source](build-from-source.md) covers SDK artifacts,
development installs and the installed C++ surface. Keep the private archive
directory while you use the configured build, since CMake may reconfigure.
