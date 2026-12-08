# Scene and DesignIR schema versions

What each scene and DesignIR schema version adds, and what the renderers refuse
instead of approximating.

## Gradients

Gradient scenes use schema version 8. The native Skia path supports linear,
elliptical radial, two-circle radial, and conic gradients with pad, repeat, or
reflect spread. Linear and conic angles follow CSS: 0 points up and angles run
clockwise. Positions are fractions of the painted box; an ellipse's `radiusX`
and `radiusY` are fractions of its width and height (0 means half), and the
two-circle form's `startRadius` and `endRadius` are fractions of its shorter
side (0 means 0). `colorSpace` names the space the stops are written in (srgb,
linear-srgb or display-p3) and `interpolation` the space they blend in (srgb,
linear-srgb or oklab); without either, gradients blend exactly as before
version 8. `repeatLength` applies to linear gradients only. A field on the
wrong kind, an unknown colour space, or two identical circles is refused with a
`VELLUM_GRADIENT_NOT_EXPRESSIBLE` diagnostic instead of being approximated.
The Canvas2D proof shell reports `VELLUM_WEB_GRADIENT_NOT_EXPRESSIBLE` for
each version 8 gradient and gradient stroke it cannot draw before drawing its
base colour.

## Vector assets

Vector assets use scene schema version 9 and DesignIR schema version 6
(`DESIGN_IR_VECTOR_ASSET_VERSION`). A `vector` node holds a compiled vector
asset: a display list of groups (transform, clip, opacity) and paths whose
fills and strokes carry colours or gradients, which the Skia renderer and the
Canvas2D shell both draw. DesignIR carries it as a `vector` node with
`properties.vector`, and vellum-ui as the `Vector` primitive. The vellum-ui
primitive and the native materializer refuse an asset the native renderer
would refuse; DesignIR checks versions and field gating, not the asset's
contents.

## SVG import

Vector assets can come from SVG. `importSvgAsset` in `@vellum/design-ir`
turns a sanitized SVG into a canonical subtree of path and group nodes when
it can, so colours bound through `colorTokens` keep following their tokens,
every element keeps a stable identity, and a change redraws only its node.
An asset over its node or path-data budget, or one using what only the
compiled form carries (user-space or transformed gradients, focal radial
gradients, diagonal linear gradients, coincident stops), becomes one
`vector` node holding a compiled display list that the Skia renderer and
the Canvas2D shell both draw. Nothing is rasterized: what only a rasterizer
draws (text, images, patterns, filters, markers) is dropped as a loss. Every
dropped or approximated feature is a loss in the DesignIR `lossReport`.
Document types, entities, scripts, event handlers, external or data
references, reference cycles, expansion past 50,000 nodes or 262,144 path
commands and points, and numbers beyond one million are refused before any
lowering.

## DesignIR versions

A DesignIR document is written at the oldest schema version that carries every
field it uses: version 1 without any of the later fields, version 2 for the
`compositing` object (blend mode, opacity, mask and isolation), 3 for material
references, 4 for animation tracks and 5 for plot bindings. Version 6 covers
path and vector nodes, `properties.path`, `properties.vector`,
`properties.image.source`, and the paint keys `transform`, `clipPath` and
`overflow`. The validator and the published schema refuse each field below the
version that adds it, whatever the document's version.
