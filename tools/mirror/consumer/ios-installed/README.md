# Installed iOS consumers

These link against an extracted iOS SDK, which holds static archives only. They
compile no Vellum implementation source and set no mirror build macro.

- `vellum-installed-ios-auv3` runs the AUv3 controller test in a plain app:
  attach, host and editor resize, teardown, and audio-unit creation from a
  worker queue.
- `vellum-installed-ios-app` opens a GPU window and embeds the extension.
- `vellum-installed-ios-extension` is an AUv3 `.appex` built with
  `APPLICATION_EXTENSION_API_ONLY`. Only its Info.plist names the SDK's controller
  class, so the runner checks that the class is in the binary.
- `vellum-installed-ios-second-skia-first` and `-last` also link another
  `SkCanvas`. The link must fail with a duplicate symbol.

The runner links all of them for the device and the simulator, and checks that no
binary loads a library that iOS does not provide. Each package must refuse a build for
the other iOS SDK, even though both are arm64. `scripts/validate_installed_sdk.py` makes
the same checks on one release archive and records them as linked, not run.

An app that links Vellum needs iOS 16.3 or later and must not link its own Skia or
Dawn. CMake looks for iOS packages only inside Apple's SDK, so pass `Vellum_DIR` or
`NO_CMAKE_FIND_ROOT_PATH` to `find_package`. The CMake package names the system frameworks. An app that links the archives
by path instead must list those frameworks itself and pass
`-Wl,-duplicate_symbols,error`: without it a Release link accepts a second Skia and
mixes the two copies. The linker has this option from Xcode 27 on. With an older Xcode the
package prints a CMake warning instead, the linker only warns, and the app links; the runner
fails there, because it requires the refusal. An extension imports `<vellum/view/platform/ios_au_editor_controller.h>` before
`<integrations/vellum-auv3-ios/ios_au_editor_controller.h>`, and must also pass `-Wl,-u,_vellum_ios_auv3_anchor`.

## `ld: N duplicate symbols`

The package passes that linker option for the app's whole link. Read the two files the
linker prints under each `duplicate symbol` line:

- One is `libvellum-skia-dawn-provider-*.a`: the app carries another Skia or Dawn.
  Remove it, or build it into a separate dynamic library that hides its symbols.
- Neither is a Vellum archive: the app defines that symbol twice by itself. A Debug
  link of the same app usually fails too. Remove one copy if you can.

If you cannot, configure with `-DVellum_ALLOW_DUPLICATE_SYMBOLS=ON`. The app then
links with whichever copy comes first, and nothing reports a second Skia.

Use verified, published device and simulator SDKs from the same release. Set
`SIMULATOR_SDK` and `DEVICE_SDK` to their extracted `sdk` directories. The runner
requires a new `IOS_CONSUMER_WORK` directory outside the source checkout and both
SDK prefixes. Build under the host's lease wrapper:

```sh
~/bin/leased-build -- python3 scripts/ios_installed_consumer.py \
  --prefix "$SIMULATOR_SDK" --device-prefix "$DEVICE_SDK" \
  --work-directory "$IOS_CONSUMER_WORK"
```

The default links only. On an approved simulator/GPU host, add `--run-runtime`
to require successful execution and the AUv3 acceptance marker. A missing
simulator, skipped run, crash, or missing marker fails.
`result.json` distinguishes link success from runtime success. Neither proves
signed physical-device behavior or GPU pixel correctness.

For a source-free host, add `--stage-only` to the command above. Transfer the
work directory (runner plus `consumer/`) and both verified SDKs to a host with
no Pulp or Vellum checkout. From that transferred directory, use a fresh work
directory and run:

```sh
~/bin/leased-build -- python3 ios_installed_consumer.py \
  --prefix "$SIMULATOR_SDK" --device-prefix "$DEVICE_SDK" \
  --work-directory "$IOS_CONSUMER_WORK" --run-runtime
```

Do not record final acceptance until a published simulator SDK has compiled
and run on that host.
