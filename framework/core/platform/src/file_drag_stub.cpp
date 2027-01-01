// Platforms without a system file drag from core/platform. Recorded drags
// still work through the common code.

#include <vellum/platform/file_drag.hpp>

#include <cstddef>

namespace vellum::platform::detail {

FileDragError begin_native_file_drag(MainThreadScope::Handle, NativeViewHandle,
                                     const FileDragRequest&, std::function<void(FileDragEnd)>,
                                     void*) {
    return FileDragError::unavailable;
}

bool drag_event_anchors(NativeViewHandle, void*) {
    return false;
}

void* make_drag_image(const DragImage&) {
    return nullptr;
}

void* make_file_drag_source(unsigned, std::function<void(FileDragEnd)>) {
    return nullptr;
}

void* shared_drag_storage(std::size_t bytes) {
    // No system drag here: one copy of the mark is enough.
    static std::max_align_t storage[16];
    return bytes <= sizeof(storage) ? storage : nullptr;
}

} // namespace vellum::platform::detail
