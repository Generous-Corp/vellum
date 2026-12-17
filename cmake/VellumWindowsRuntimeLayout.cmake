# Windows has no rpath: an executable finds a DLL only beside itself. Vellum's
# test executables are built in several directories and load the Skia/Dawn
# provider and the mirror images, so with the default layout each one failed to
# start with 0xc0000135 (DLL not found). Build every executable and DLL into
# one directory so they sit together, and so Skia's icudtl.dat can be staged
# once beside them all.
#
# A normal variable, like the runtime library default: it covers this project's
# targets only, and a caller that names its own directory keeps it.
if(WIN32 AND NOT DEFINED CMAKE_RUNTIME_OUTPUT_DIRECTORY)
    set(CMAKE_RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
endif()
