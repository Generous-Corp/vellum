#!/usr/bin/env bash
# published_sdk_smoke.sh ubuntu|fedora|arch|macos
#
# Does what a new user does with the published CLI and SDK: install Pulp, make
# a plug-in, build it, sign it (macOS) and package it. On Linux it first
# installs the packages docs/guides/platforms/linux.md names; run it as root in
# a clean container of that distribution:
#
#   docker run --rm -v "$PWD:/pulp:ro" ubuntu:24.04 \
#       bash /pulp/tools/ci/published_sdk_smoke.sh ubuntu
#
# The macOS case runs only on a GitHub-hosted runner, because it installs into
# $HOME. The Linux cases also run in a container, as above.
#
# PULP_VERSION picks a version; the default is the latest published release.
# PULP_SMOKE_CLI and PULP_SMOKE_SDK, the paths of two release archives, test a
# release that is not published yet.
set -euo pipefail

distro=${1:?usage: published_sdk_smoke.sh ubuntu|fedora|arch|macos}
root=$(cd "$(dirname "$0")/../.." && pwd)
guide=$root/docs/guides/platforms/linux.md

if [ "${RUNNER_ENVIRONMENT:-}" != github-hosted ] &&
    { [ "$distro" = macos ] || [ ! -e /.dockerenv ]; }; then
    echo "error: this test installs software; it runs only on a GitHub-hosted runner, and for Linux also in a Docker container" >&2
    exit 1
fi

# The container has no curl; the installer needs it, the guide's reader has it.
case $distro in
ubuntu) install='apt-get install' fetch='curl ca-certificates'
        export DEBIAN_FRONTEND=noninteractive; apt-get update -qq ;;
fedora) install='dnf install' fetch='curl tar gzip' ;;
arch)   install='pacman -S' fetch='curl'; pacman -Syu --noconfirm --quiet >/dev/null ;;
macos)  install= ;;
*) echo "error: unknown distribution $distro" >&2; exit 2 ;;
esac
if [ -n "$install" ]; then
    packages=$(sed -n "s/^sudo $install \(.*\)\$/\1/p" "$guide" | head -1)
    [ -n "$packages" ] || { echo "error: no '$install' line in $guide" >&2; exit 1; }
    echo "== documented packages: $packages"
fi
case $distro in
ubuntu) apt-get install -y -qq --no-install-recommends $packages $fetch >/dev/null ;;
fedora) dnf install -y -q $packages $fetch >/dev/null ;;
arch)   pacman -S --noconfirm --needed --quiet $packages $fetch >/dev/null ;;
esac

if [ -n "${PULP_SMOKE_SDK:-}" ]; then
    echo "== use the SDK from $PULP_SMOKE_SDK"
    : "${PULP_SMOKE_CLI:?PULP_SMOKE_SDK also needs PULP_SMOKE_CLI}"
    export PULP_INSTALL_ARCHIVE=$PULP_SMOKE_CLI PULP_SKIP_SDK_INSTALL=1
    unpacked=$(mktemp -d); tar -xzf "$PULP_SMOKE_SDK" -C "$unpacked"
    version=$(cat "$unpacked/pulp-sdk/version.txt")
    mkdir -p "$HOME/.pulp/sdk"; mv "$unpacked/pulp-sdk" "$HOME/.pulp/sdk/$version"
fi
echo "== install Pulp"
sh "$root/tools/install/install.sh"
export PATH="$HOME/.pulp/bin:$PATH"
pulp version
GIT_CONFIG_GLOBAL=$(mktemp); export GIT_CONFIG_GLOBAL
git config --global user.name "Pulp smoke"
git config --global user.email smoke@example.invalid

work=$(mktemp -d)/work; mkdir "$work"; cd "$work"
echo "== pulp create"; pulp create demo | tee ../create.log
if [ -n "${PULP_SMOKE_SDK:-}" ] && grep -q 'Downloading Pulp SDK' ../create.log; then
    echo "error: the CLI did not use the SDK it was given" >&2; exit 1
fi
cd demo
echo "== pulp build"; pulp build
if [ "$distro" = macos ]; then echo "== pulp ship sign"; pulp ship sign --identity -; fi
echo "== pulp ship package"; pulp ship package --version 1.0.0
ls -l artifacts

echo "== every plug-in loads with the libraries on this machine"
found=0
while IFS= read -r module; do
    found=1; echo "$module"
    if [ "$distro" = macos ]; then
        codesign --verify --strict "$module"
        name=$(/usr/libexec/PlistBuddy -c 'Print CFBundleExecutable' "$module/Contents/Info.plist")
        /usr/bin/python3 -I -c 'import ctypes, sys; ctypes.CDLL(sys.argv[1])' "$module/Contents/MacOS/$name"
    elif ldd -r "$module" 2>&1 | grep -E 'not found|undefined symbol'; then
        echo "error: $module does not load" >&2; exit 1
    fi
done < <(if [ "$distro" = macos ]; then
             find build-ship -type d \( -name '*.clap' -o -name '*.vst3' -o -name '*.component' \) -prune
         else
             find build-ship build -type f \( -name '*.clap' -o -path '*.vst3/*.so' -o -path '*.lv2/*.so' \)
         fi 2>/dev/null | grep -v /_deps/)
[ "$found" = 1 ] || { echo "error: no plug-in was built" >&2; exit 1; }

if [ "$distro" = ubuntu ]; then
    echo "== the package installs"
    deb=$(find "$PWD/artifacts" -name '*.deb' | head -1)
    [ -n "$deb" ] || { echo "error: no .deb was made" >&2; exit 1; }
    apt-get install -y -qq "$deb" >/dev/null
    dpkg -L "$(dpkg-deb -f "$deb" Package)" | grep -E '\.(clap|vst3|lv2)'
else
    [ -n "$(find artifacts -type f | head -1)" ] || { echo "error: no package was made" >&2; exit 1; }
fi
echo "OK: the published SDK builds and packages a plug-in on $distro."
