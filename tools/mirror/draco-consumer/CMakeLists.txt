cmake_minimum_required(VERSION 3.24)
project(VellumDracoConsumer LANGUAGES CXX)

find_package(Vellum CONFIG REQUIRED)
add_executable(vellum-draco-consumer main.cpp)
target_link_libraries(vellum-draco-consumer PRIVATE Vellum::MirrorRender_2d)
