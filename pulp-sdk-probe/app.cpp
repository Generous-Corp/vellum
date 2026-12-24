#include <pulp/render/gpu_surface.hpp>
#include <cstdio>
extern "C" int check_exceptions();
int main(int argc, char**) {
    // Never taken: the call only has to pull in the renderer.
    if (argc > 5) return pulp::render::GpuSurface::create_dawn() ? 1 : 2;
    return check_exceptions();
}
