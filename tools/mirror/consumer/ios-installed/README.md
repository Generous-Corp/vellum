# Installed iOS AUv3 consumer

This consumer links `Vellum::IOSAUv3` from an extracted SDK. Its test exercises
attach, host and editor resize, teardown, and audio-unit creation from a worker
queue. It compiles no Vellum implementation source and sets no mirror build macro.
The package rejects an iPhoneOS archive when the consumer targets the simulator,
even when both architectures are arm64.

Use verified, published device and simulator SDKs from the same release. Set
`SIMULATOR_SDK` and `DEVICE_SDK` to their extracted `sdk` directories. The runner
requires a new `IOS_CONSUMER_WORK` directory outside the source checkout and both
SDK prefixes. Build under the host's lease wrapper:

```sh
~/bin/leased-build -- python3 scripts/ios_installed_consumer.py \
  --prefix "$SIMULATOR_SDK" --device-prefix "$DEVICE_SDK" \
  --work-directory "$IOS_CONSUMER_WORK"
```

The default compiles only. On an approved simulator/GPU host, add `--run-runtime`
to require successful execution and the AUv3 acceptance marker. A missing
simulator, skipped run, crash, or missing marker fails. The runner stages the
SDK's library directories inside the test bundle, preserving their layout.
`result.json` distinguishes compile success from runtime success. Neither proves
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
