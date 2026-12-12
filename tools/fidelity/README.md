# Import fidelity tools

Dependency-free tools for judging an imported render against its reference.
They read and write PNG through `cli/vellum_png.py`, so they run in a sterile
checkout with no Pillow and no font files.

- `reference_diff.py REFERENCE CANDIDATE [--threshold 0.85] [--size WxH] [--json] [--residual-json PATH]`
  scores a candidate (40% histogram cosine, 60% mean pixel distance), flags a
  blank candidate, and sorts the result into a tier: pass, close,
  wrong-variant, fundamental or blank. The histogram half is position-blind,
  so a high score does not mean the layout is right. Both images are resized
  to `--size` (default 1320x860) with a Lanczos filter that reproduces
  Pillow's output, so scores match the Pillow-based scorer. Exit 0 is pass,
  1 is fail, 2 is cannot compare.
- `montage.py --out OUT [--columns N] [--no-labels] PATH[:Label] ...` stacks
  images under titled bars so a comparison names its panels. Labels use a
  built-in 5x7 bitmap font; panels scale with Pillow's bicubic filter,
  reproduced without Pillow.

Use the source-built `vellum-design-ab` to score a native capture against a
source or reference PNG. Build the target with the
[design pipeline](../../authoring/design_pipeline/CMakeLists.txt) and pass
`reference.png actual.png`. The tool reports similarity and pixel differences.
Pass `--fail-below 0.85` to apply a similarity threshold.

See [capture and comparison](../../docs/cli/capture.md) for the installed
CLI's offscreen PNG capture, exact pixel comparison and optional diff PNG.
