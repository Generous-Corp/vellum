// Stands in for a plug-in built on another Vellum version and loaded first: this
// image exports a weak vtable under the name of the provider's own Skia surface,
// with other functions behind it. dyld gives every image that coalesces the
// name the first copy loaded, so a provider that exports its weak vtables would
// call these, find no Graphite context and open the editor without the GPU.

namespace {
long older_function() { return 0; }
}

#define OLDER_8 older_function, older_function, older_function, older_function, \
                older_function, older_function, older_function, older_function

using VtableSlot = long (*)();

// Offset to top, typeinfo, then more functions than the real class has.
extern "C" __attribute__((weak, visibility("default"))) const VtableSlot older_vtable[]
    asm("__ZTVN6vellum6render15SkiaSurfaceImplE");
extern "C" const VtableSlot older_vtable[] = {nullptr, nullptr, OLDER_8, OLDER_8, OLDER_8,
                                              OLDER_8, OLDER_8, OLDER_8, OLDER_8, OLDER_8};
