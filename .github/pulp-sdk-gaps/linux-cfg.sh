#!/bin/bash
# The build type reaches cmake --build and ctest: the CLI and Rust tests, and
# the watch and ship tests again with each call as it was.
set -euo pipefail
cd pulp
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release -DPULP_BUILD_TESTS=ON -DPULP_BUILD_EXAMPLES=OFF -DPULP_ENABLE_GPU=ON > ../configure.log 2>&1 || { tail -60 ../configure.log; exit 1; }
b() { cmake --build build --parallel 4 --target "$@" -- -k 0 > ../build.log 2>&1 || { grep -nE "error|FAILED|undefined|ninja:" ../build.log | cut -c1-400 | head -40; return 1; }; }
b pulp-cli pulp-test-cli-configure-defaults
t=$(find "$PWD/build" -name pulp-test-cli-configure-defaults -type f -perm -u+x | head -1); bad=0
echo "=== C++"; "$t" > ../t.log 2>&1 || bad=1; tail -40 ../t.log; grep -qi skipped ../t.log && { echo "a test was skipped"; bad=1; }
echo "=== rust"; (cd experimental/pulp-rs && cargo test --quiet orchestrate:: 2>&1 | tail -25) || bad=1
c() { # NAME FILE SED TEST
  cp "$2" ../keep; sed -i "$3" "$2"
  if cmp -s "$2" ../keep; then echo "control $1 changes nothing"; bad=1; return 0; fi
  b pulp-cli
  if "$t" "$4" > ../c.log 2>&1; then echo "control $1 passed: the test cannot fail"; bad=1; else echo "control $1 failed as it must"; grep -A2 "with expansion" ../c.log | head -6; fi
  cp ../keep "$2"
}
c rebuild tools/cli/cli_common.cpp 's/pulp::cli::cmake_build_command(opts.build_dir, capped_build.args)/"cmake --build " + opts.build_dir.string()/' "the watch loops*"
c watch-ctest tools/cli/cli_common.cpp 's/pulp::cli::ctest_command(opts.build_dir, opts.build_args) + " --output/"ctest --test-dir " + opts.build_dir.string() + " --output/' "the watch loops*"
c build-plan tools/cli/build_plan.cpp 's/pulp::cli::cmake_build_command(config_.build_dir, capped_build_.args)/"cmake --build " + config_.build_dir.string()/' "the watch loops*"
c ship tools/cli/cmd_ship.cpp 's/run_governed_cmake_build(root, ship_dir, config_args,/run_governed_cmake_build(root, ship_dir, {},/' "PULP_BUILD_TYPE does not*"
exit $bad
