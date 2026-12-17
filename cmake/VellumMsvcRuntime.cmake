# Default MSVC runtime for the Vellum directory scope: the static runtime the
# locked Skia and Dawn archives were built with. Included, not a function, so the
# normal variable below lands in the including directory and is inherited by its
# subdirectories only. A runtime the caller already chose, in the cache or in an
# enclosing scope, is left alone.
if(MSVC AND NOT DEFINED CMAKE_MSVC_RUNTIME_LIBRARY)
    set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")
endif()
