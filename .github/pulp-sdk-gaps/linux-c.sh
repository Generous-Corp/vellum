#!/bin/bash
# A plug-in from `pulp create` must package against an SDK built from the patch.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_PROFILE=release > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
cmake --build build --parallel 4 --target pulp-sdk-install-dependencies pulp-cli -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; exit 1; }
cmake --install build --prefix "$RUNNER_TEMP/sdk" > ../install.log 2>&1 || { tail -40 ../install.log; exit 1; }
cd ..; R=https://github.com/Generous-Corp/pulp/releases/download/v1.309.0; mkdir -p cli w
curl -fsSL $R/pulp-linux-x64.tar.gz -o cli.tgz; curl -fsSL $R/SHA256SUMS -o S; (d=$(grep ' pulp-linux-x64.tar.gz$' S | cut -d' ' -f1); echo "$d  cli.tgz" | sha256sum -c -); tar xzf cli.tgz -C cli
old=$(find "$PWD/cli" -name pulp -type f | head -1); new=$(find "$PWD/pulp/build" -name pulp-cpp -type f -perm -u+x | head -1); echo "old $old"; echo "new $new"
echo "=== the clean-machine test, in a container, with the SDK and pulp-cpp built from the patch"
mkdir -p a t; cp -a "$RUNNER_TEMP/sdk" t/pulp-sdk; tar czf a/sdk.tgz -C t pulp-sdk; cat t/pulp-sdk/version.txt
cp -a cli t/cli; cp "$new" "$(dirname "$(find t/cli -name pulp-cpp -type f | head -1)")/pulp-cpp"; tar czf a/cli.tgz -C "$(dirname "$(find t/cli -name pulp -type f | head -1)")" .
G="$GITHUB_WORKSPACE/.github/pulp-sdk-gaps"; mkdir s; cp -a "$G/smoke/." s/; cp pulp/docs/guides/platforms/linux.md s/docs/guides/platforms/linux.md
rc=0; docker run --rm -v "$PWD/s:/pulp:ro" -v "$PWD/a:/a:ro" -e PULP_SMOKE_CLI=/a/cli.tgz -e PULP_SMOKE_SDK=/a/sdk.tgz ubuntu:24.04 bash /pulp/tools/ci/published_sdk_smoke.sh ubuntu > smoke.log 2>&1 || rc=$?; tail -60 smoke.log | cut -c1-260; echo "clean-machine test: exit $rc"; smoke=$rc
git config --global user.name probe; git config --global user.email probe@example.invalid
cd w; "$old" create demo --no-build > create.log 2>&1 || { tail -30 create.log; exit 1; }; (cd demo; "$old" build > ../b0.log 2>&1 || { tail -30 ../b0.log; exit 1; }); cd demo
echo "=== control: the released SDK"; if "$new" ship package --version 1.0.0 > ../p0.log 2>&1; then echo "UNEXPECTED: the released SDK packages"; else grep -E 'devenv|refusing' ../p0.log; fi
echo "=== the SDK built from the patch"; mv ~/.pulp/sdk/1.309.0 ~/.pulp/sdk-released; cp -a "$RUNNER_TEMP/sdk" ~/.pulp/sdk/1.309.0; ls ~/.pulp/sdk/1.309.0; cat ~/.pulp/sdk/1.309.0/version.txt; grep -E 'profile|bridge_exec' ~/.pulp/sdk/1.309.0/sdk-provenance.json
cmake -E rm -rf build build-ship artifacts
"$new" build > ../b.log 2>&1 || { tail -40 ../b.log; exit 1; }
rc=0; "$new" ship package --version 1.0.0 > ../p1.log 2>&1 || rc=$?; grep -vE '^\[|Building' ../p1.log | tail -30; echo "exit $rc"; ls -l artifacts; [ $rc = 0 ]
grep -q 'scan clean' ../p1.log; grep 'scan clean' ../p1.log | grep -q dev-env-off
for d in artifacts/*.deb; do dpkg-deb --info "$d"; sudo apt-get install -y -qq "$PWD/$d"; dpkg -L "$(dpkg-deb -f "$d" Package)" | tail -12; done
echo "=== the same scan as pulp's own list, over the plug-ins"; find build-ship \( -name '*.so' -o -name '*.clap' \) -type f | while read -r f; do ! grep -qaE 'PULP_DEV_HOT_RELOAD|PULP_PARTIAL_REPAINT' "$f" || { echo "$f still carries a switch"; exit 1; }; done
exit $smoke
