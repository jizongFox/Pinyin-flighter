cmake_minimum_required(VERSION 3.16)
project(cloudpinyin-fake VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_CXX_VISIBILITY_PRESET hidden)
set(CMAKE_VISIBILITY_INLINES_HIDDEN ON)

include(GNUInstallDirs)

# Prefer installed Fcitx5 -dev packages. If they are absent, pass
# -DFCITX5_DEV_PREFIX=/path/to/extracted/usr to use unpacked headers
# while still linking the distro runtime libraries.
set(FCITX5_DEV_PREFIX "" CACHE PATH "Prefix containing unpacked Fcitx5 -dev files")
find_package(Fcitx5Core 5.1.19 QUIET)

set(FCITX5_INCLUDE_DIRS "")
set(FCITX5_LIBRARIES "")

if(Fcitx5Core_FOUND)
    set(FCITX5_LIBRARIES Fcitx5::Core)
    include("${FCITX_INSTALL_CMAKECONFIG_DIR}/Fcitx5Utils/Fcitx5CompilerSettings.cmake")
else()
    if(NOT FCITX5_DEV_PREFIX)
        if(DEFINED ENV{FCITX5_DEV_PREFIX})
            set(FCITX5_DEV_PREFIX "$ENV{FCITX5_DEV_PREFIX}")
        endif()
    endif()
    if(NOT FCITX5_DEV_PREFIX)
        message(FATAL_ERROR
            "Fcitx5Core was not found. Install libfcitx5core-dev "
            "libfcitx5utils-dev libfcitx5config-dev fcitx5-modules-dev "
            "fcitx5-module-cloudpinyin-dev, or set FCITX5_DEV_PREFIX to an "
            "extracted -dev prefix.")
    endif()

    foreach(_subdir Core Utils Config Module)
        list(APPEND FCITX5_INCLUDE_DIRS
            "${FCITX5_DEV_PREFIX}/include/Fcitx5/${_subdir}")
    endforeach()

    find_library(FCITX5CORE_LIBRARY NAMES Fcitx5Core libFcitx5Core.so.7
        PATHS /usr/lib/x86_64-linux-gnu REQUIRED)
    find_library(FCITX5UTILS_LIBRARY NAMES Fcitx5Utils libFcitx5Utils.so.2
        PATHS /usr/lib/x86_64-linux-gnu REQUIRED)
    find_library(FCITX5CONFIG_LIBRARY NAMES Fcitx5Config libFcitx5Config.so.6
        PATHS /usr/lib/x86_64-linux-gnu REQUIRED)
    set(FCITX5_LIBRARIES
        ${FCITX5CORE_LIBRARY}
        ${FCITX5UTILS_LIBRARY}
        ${FCITX5CONFIG_LIBRARY})
    message(STATUS "Using unpacked Fcitx5 headers from ${FCITX5_DEV_PREFIX}")
endif()

add_library(cloudpinyin-fake MODULE src/addon.cpp src/fake_suggest.cpp)
target_include_directories(cloudpinyin-fake PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
    ${FCITX5_INCLUDE_DIRS})
target_link_libraries(cloudpinyin-fake PRIVATE ${FCITX5_LIBRARIES})
target_compile_options(cloudpinyin-fake PRIVATE -Wall -Wextra)
set_target_properties(cloudpinyin-fake PROPERTIES
    PREFIX "lib"
    OUTPUT_NAME "cloudpinyin-fake"
    LINKER_LANGUAGE CXX)

configure_file(src/cloudpinyin.conf.in
    ${CMAKE_CURRENT_BINARY_DIR}/addon/cloudpinyin.conf @ONLY)

add_executable(load_test src/load_test.cpp)
target_include_directories(load_test PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src
    ${FCITX5_INCLUDE_DIRS})
target_link_libraries(load_test PRIVATE ${FCITX5_LIBRARIES})
add_dependencies(load_test cloudpinyin-fake)

add_executable(fake_suggest_test src/fake_suggest.cpp src/fake_suggest_test.cpp)
target_include_directories(fake_suggest_test PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/src)

enable_testing()
add_test(NAME fake_suggest COMMAND fake_suggest_test)
add_test(NAME load_v0a COMMAND load_test
    "${CMAKE_CURRENT_BINARY_DIR}/addon" "${CMAKE_CURRENT_BINARY_DIR}" v0a)
add_test(NAME load_v0b COMMAND load_test
    "${CMAKE_CURRENT_BINARY_DIR}/addon" "${CMAKE_CURRENT_BINARY_DIR}" v0b)

install(TARGETS cloudpinyin-fake
    LIBRARY DESTINATION "${CMAKE_INSTALL_LIBDIR}/fcitx5")
install(FILES "${CMAKE_CURRENT_BINARY_DIR}/addon/cloudpinyin.conf"
    DESTINATION "${CMAKE_INSTALL_DATADIR}/fcitx5/addon")
