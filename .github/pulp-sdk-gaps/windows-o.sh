#!/bin/bash
# Is the exception object built before a program that is built by itself?
set -uo pipefail
cd pulp; helper=tools/cmake/PulpLinkObjects.cmake; cp $helper ../fixed.cmake
for v in before after; do
 if [ $v = before ]; then git show HEAD:$helper > $helper; else cp ../fixed.cmake $helper; fi
 cmake -S . -B b$v -DPULP_BUILD_TESTS=OFF -DPULP_BUILD_EXAMPLES=OFF -DFETCHCONTENT_BASE_DIR="$PWD/fc" > ../c.log 2>&1 || { tail -40 ../c.log; exit 1; }
 echo "=== $v: projects that wait for the object: $(grep -l 'pulp-windows-std-exceptions.vcxproj' $(find b$v -name '*.vcxproj') | wc -l); pulp-cli: $(grep -c 'pulp-windows-std-exceptions.vcxproj' b$v/tools/cli/pulp-cli.vcxproj)"
done
cmake --build bafter --config Release --parallel 4 --target pulp-cli > ../b.log 2>&1; rc=$?; grep -E 'LNK|error C' ../b.log | head; echo "pulp-cli after: exit $rc"; exit $rc
