## Summary

Port the reusable timeline-editor projection and pointer-neutral hit-test kernel into Vellum.

## Included

- Vellum-owned timeline identity and tick value types.
- Tick and MIDI pitch viewport projections with fail-closed validation.
- Pointer-neutral projected-item hit testing with edge-region selection.
- Focused CTest coverage for projection, clamping, validation, and paint-order ties.
- Framework provenance rows and the `vellum.timeline-editor` CTest class.

## Follow-up stack

The editor-host interfaces and ArrangerView/PianoRollView remain in the handoff branches recorded in `NEEDS-LEAD.md`.

## Validation

- `~/bin/leased-build -- cmake -S . -B build-timeline -DVELLUM_BUILD_TESTS=ON -DVELLUM_ENABLE_GPU=OFF -DVELLUM_ENABLE_GRAPHICS=OFF -DVELLUM_ENABLE_AUTHORING=OFF -DVELLUM_BUILD_SMOKE_NATIVE=OFF -DVELLUM_ENABLE_MIRROR=OFF`
- `~/bin/leased-build -- cmake --build build-timeline --target vellum-timeline-editor-test`
- `ctest --test-dir build-timeline -R '^vellum.timeline-editor$' --output-on-failure`
