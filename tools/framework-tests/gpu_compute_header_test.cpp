#include <vellum/render/gpu_compute.hpp>

int check(vellum::render::GpuCompute& compute, vellum::render::GpuSurface& surface) {
    return compute.initialize_from_surface(surface) ? 0 : 1;
}

int main() {
    return 0;
}
