# Script canvas graphics

## Fill a path

On a canvas with Skia rendering, assign an object with a `sksl` string and optional
`uniforms` to `fillStyle`. Call `fill()` or `fill("evenodd")` after building the
path. This example shades a ring and preserves its hole.

```js
ctx.beginPath();
ctx.arc(64, 64, 56, 0, 2 * Math.PI);
ctx.moveTo(92, 64);
ctx.arc(64, 64, 28, 0, 2 * Math.PI);
ctx.fillStyle = {
    sksl: `
        uniform float2 resolution;
        uniform float gain;
        half4 main(float2 p) {
            float t = clamp(p.x / resolution.x, 0.0, 1.0);
            return half4(gain * t, 0.2, gain * (1.0 - t), 1.0);
        }`,
    uniforms: { gain: 0.85 }
};
ctx.fill("evenodd");
ctx.fillStyle = "#fff";
```

Coordinates are local to the current transform. The runtime binds `resolution`
to the current canvas width and height on every replay. Declaring it as a
`float2` is optional. Supplying a value for it is an error. Path shaders
accept up to 65,536 bytes of UTF-8 source and 64 named uniforms with names
up to 64 bytes each. The bridge checks these limits before compilation.
Only `resolution` is automatic. Names such as `value`, `time` and `reach`
can take vectors. For example, supply `{value: [0.25, 0.75]}` for a
`float2 value` uniform. Use finite numbers or arrays of one to four
numbers for named float uniforms. Match each declared width. A compilation or
binding error throws before the bridge records the fill. The path remains
available to subsequent strokes and fills.

Only path fills accept this style. Use a color, gradient or pattern for
strokes, text and rectangle calls. To shade a rectangle, first add it to the
current path. An unknown style object raises a type error when used for drawing.
A bridge without the shader entry point rejects the call before recording a
solid fill. Older bridges keep their solid fallback for gradients and
patterns. A backend without shader drawing skips the fill and logs the first
failure. Skia ignores Canvas2D `globalAlpha` on this drawing path. For
translucent output, return premultiplied color and alpha in the shader.

The path fill virtual is appended after the existing Canvas methods. Rebuild
C++ consumers and custom backends together against the same SDK artifact.
An older backend has no slot for the new call.

## Encoder copies and readback

The script command encoder rejects all four buffer and texture copy directions
at encoding time. A refused copy invalidates the encoder and its command
buffers. Calling `finish()` throws, and submitting a batch containing any
of those buffers fails before any command runs. Start a fresh encoder.
If the original bytes are on the CPU, use
`queue.writeBuffer()` for a buffer or `queue.writeTexture()` for a texture.
These uploads cannot copy a GPU-only source.

The script bridge has no verified compute result or pixel readback on this
revision. A successful submission or a zero-filled array cannot establish that
a dispatch ran. For CPU calculations, retain the input and upload the result.
For images, keep the original RGBA bytes and draw them with `putImageData()`.
This does not recover rasterized pixels. Rely only on formats and module
imports tested on the target runtime.

## Checks

Run the script tests from the repository root.

```sh
node --test scripts/test_encoder_copy_refusal.mjs scripts/test_canvas_shader_path.mjs
```

The native test targets are `vellum-framework-widget-bridge-test` for command
recording and `vellum-framework-canvas-path-raster-test` for device pixels.
Set `VELLUM_PATH_SHADER_PNG` to a writable filename to save the path capture.
A skipped device test supplies no pixel evidence.
