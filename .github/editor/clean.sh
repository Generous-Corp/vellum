#!/bin/bash
# In an untouched container: a desktop's own libraries, no added package source.
set -uo pipefail
root=/home/runner/work/_temp; mkdir -p $root; tar -C $root -xzf "$GITHUB_WORKSPACE/out/t.tgz"; . /etc/os-release
echo "== $PRETTY_NAME"; dpkg-query -W -f '${Package} ${Version}\n' libstdc++6; ls /etc/apt/sources.list.d; strings -a /usr/lib/x86_64-linux-gnu/libstdc++.so.6 | grep -E '^GLIBCXX_3' | sort -V | tail -1
unset CI # Pulp opens no plug-in editor where CI is set; a desktop does not set it.
cd $root; bad=0; missing=0; runs=0
one() { rc=0; timeout -k 5 100 xvfb-run -a -s "-screen 0 1280x1024x24" "$@" > /tmp/log 2>&1 || rc=$?; echo "RESULT $VERSION_ID $SDK $(basename "${2:-$1}"): rc $rc; $(grep -E 'OPENED|NOT LOADED|GLIBCXX|All tests|^ok|test cases' /tmp/log | tr '\n' ' ' | cut -c1-400)"; runs=$((runs+1)); [ $rc != 0 ] && grep -qE "version .GLIBCXX_3\.4\.3[12]. not found" /tmp/log && missing=$((missing+1)); [ $rc = 0 ] || { bad=1; tail -30 /tmp/log; }; }
for n in 1 2 3; do while read -r p; do one ./open-plugin "$root/$p"; done < "$GITHUB_WORKSPACE/out/plugins"; one "$root/$(cat "$GITHUB_WORKSPACE/out/bin")"; done
if [ "$SDK" = new ]; then one vsdk/runtime-test; fi
if [ "$SDK" = old ] && [ "$VERSION_ID" = 22.04 ]; then
  echo "CONTROL: $missing of $runs starts refused for the missing C++ library version"; [ $runs = 9 ] && [ $missing = 9 ]; exit $?
fi
[ $runs -ge 9 ] || bad=1
exit $bad
