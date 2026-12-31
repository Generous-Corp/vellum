#pragma once

namespace vellum::rmlui::dawn_detail {
// Uniform members use vec4 slots so C++ and WGSL agree on array alignment.
inline constexpr const char* shader = R"wgsl(
struct Params {
    transform: mat4x4f,
    translation: vec4f,
    rect: vec4f,
    data: array<vec4f, 24>,
};
@group(0) @binding(0) var<uniform> u: Params;
@group(0) @binding(1) var image: texture_2d<f32>;
@group(0) @binding(2) var mask: texture_2d<f32>;
@group(0) @binding(3) var linear_sampler: sampler;
@group(0) @binding(4) var nearest_sampler: sampler;
struct Out {
    @builtin(position) position: vec4f,
    @location(0) colour: vec4f,
    @location(1) uv: vec2f,
};
@vertex fn geometry(@location(0) p: vec2f, @location(1) c: vec4f,
                    @location(2) uv: vec2f) -> Out {
    var o: Out;
    o.position = u.transform * vec4f(p + u.translation.xy, 0, 1);
    o.position.z = (o.position.z + o.position.w) * 0.5;
    o.colour = c;
    o.uv = uv;
    return o;
}
@vertex fn full(@builtin(vertex_index) id: u32) -> Out {
    let p = vec2f(f32((id << 1u) & 2u), f32(id & 2u));
    var o: Out;
    o.position = vec4f(p * vec2f(2, -2) + vec2f(-1, 1), 0, 1);
    o.colour = vec4f(1);
    o.uv = mix(u.rect.xy, u.rect.zw, p);
    return o;
}
@fragment fn colour(o: Out) -> @location(0) vec4f { return o.colour; }
@fragment fn textured(o: Out) -> @location(0) vec4f {
    return textureSample(image, linear_sampler, o.uv) * o.colour;
}
@fragment fn copy(o: Out) -> @location(0) vec4f {
    return textureSample(image, nearest_sampler, o.uv);
}
@fragment fn linear_copy(o: Out) -> @location(0) vec4f {
    return textureSample(image, linear_sampler, o.uv);
}
@fragment fn transparent(o: Out) -> @location(0) vec4f { return vec4f(0); }
@fragment fn opacity(o: Out) -> @location(0) vec4f {
    return textureSample(image, nearest_sampler, o.uv) * u.data[0].x;
}
@fragment fn matrix(o: Out) -> @location(0) vec4f {
    let c = textureSample(image, nearest_sampler, o.uv);
    let m = mat4x4f(u.data[0], u.data[1], u.data[2], u.data[3]);
    return vec4f((m * c).rgb, c.a);
}
@fragment fn blur(o: Out) -> @location(0) vec4f {
    var c = vec4f(0);
    for (var i = -3; i <= 3; i++) {
        let uv = o.uv - f32(i) * u.data[0].xy;
        let inside = step(u.data[1].xy, uv) * step(uv, u.data[1].zw);
        c += textureSample(image, linear_sampler, uv) * inside.x * inside.y * u.data[2][abs(i)];
    }
    return c;
}
@fragment fn shadow(o: Out) -> @location(0) vec4f {
    let uv = o.uv - u.data[0].xy;
    let inside = step(u.data[1].xy, uv) * step(uv, u.data[1].zw);
    return textureSample(image, nearest_sampler, uv).a * inside.x * inside.y * u.data[2];
}
@fragment fn mask_image(o: Out) -> @location(0) vec4f {
    return textureSample(image, nearest_sampler, o.uv) * textureSample(mask, nearest_sampler, o.uv).a;
}
@fragment fn gradient(o: Out) -> @location(0) vec4f {
    let func = i32(u.data[0].x);
    let count = i32(u.data[0].y);
    let d = o.uv - u.data[0].zw;
    let v = u.data[1].xy;
    var t = 0.0;
    if (func == 0 || func == 3) { t = dot(v, d) / dot(v, v); }
    else if (func == 1 || func == 4) { t = length(v * d); }
    else {
        let r = mat2x2f(vec2f(v.x, -v.y), vec2f(v.y, v.x)) * d;
        t = 0.5 + atan2(-r.x, r.y) / 6.283185307179586;
    }
    let last = count - 1;
    if (func >= 3) {
        let t0 = u.data[18].x;
        let span = u.data[18 + last / 4][last % 4] - t0;
        if (span > 0) { t = t0 + (t - t0) - span * floor((t - t0) / span); }
    }
    var c = u.data[2];
    for (var i = 1; i < count; i++) {
        let a = u.data[18 + (i - 1) / 4][(i - 1) % 4];
        let b = u.data[18 + i / 4][i % 4];
        var w = select(0.0, 1.0, t >= b);
        if (b > a) { w = smoothstep(a, b, t); }
        c = mix(c, u.data[2 + i], w);
    }
    return o.colour * c;
}
)wgsl";
}
