# Builds the decoder test against an installed SDK that must have the decoder.
cmake_minimum_required(VERSION 3.24)
project(VellumDracoConsumer LANGUAGES CXX)

set(VELLUM_FRAMEWORK_TESTS "" CACHE PATH "The folder tools/framework-tests")
find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-draco-consumer "${VELLUM_FRAMEWORK_TESTS}/draco_decoder_test.cpp")
target_compile_definitions(vellum-draco-consumer PRIVATE VELLUM_TEST_EXPECT_DRACO=1)
target_link_libraries(vellum-draco-consumer PRIVATE Vellum::MirrorRender_2d)
