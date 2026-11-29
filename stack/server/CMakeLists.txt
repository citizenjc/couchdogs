# Couchdogs' Moonlight server (M6a): one binary that captures a screen's
# PipeWire node and its sink monitor, encodes with libavcodec and speaks the
# Moonlight protocol to a client (ADR 0012, 0015).
#
# Wolf's protocol library is vendored in third_party/wolf (see its ORIGIN for
# the pinned commit and what we changed). Its dependencies keep Wolf's pinned
# refs; Boost comes from the distribution, since the protocol library only
# needs Boost's headers.
cmake_minimum_required(VERSION 3.25)
project(couchdogs-server VERSION 0.1.0 LANGUAGES CXX C)

set(CMAKE_CXX_STANDARD 23)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
# Static libraries: the runtime image carries the binary and its runtime
# libraries, not a copy of Wolf's code as separate .so files.
set(BUILD_SHARED_LIBS OFF)
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release CACHE STRING "" FORCE)
endif()

include(CTest)
include(FetchContent)

# Wolf populates nanors and cpp-peglib with FetchContent_Populate(name), which
# CMake 3.30 deprecates and CMake 4 removes; Wolf keeps the old behaviour in its
# root CMakeLists and so do we, so the vendored code builds unmodified.
if(POLICY CMP0169)
    cmake_policy(SET CMP0169 OLD)
endif()
# Let the options below (immer_BUILD_TESTS and friends) win over the defaults
# immer declares.
if(POLICY CMP0077)
    cmake_policy(SET CMP0077 NEW)
    set(CMAKE_POLICY_DEFAULT_CMP0077 NEW)
endif()

list(APPEND CMAKE_MODULE_PATH ${CMAKE_CURRENT_SOURCE_DIR}/cmake)
include(TargetLinkLibrariesSystem)

# Boost, headers only. Wolf's library links ${Boost_LIBRARIES} and includes
# ${Boost_INCLUDE_DIRS}, which only FindBoost's module mode sets; Boost's config
# mode (what Debian ships) sets imported targets instead. Fill the variables in
# so the vendored CMakeLists works either way.
find_package(Boost 1.83 REQUIRED)
if(NOT Boost_LIBRARIES)
    set(Boost_LIBRARIES Boost::headers)
endif()
if(NOT Boost_INCLUDE_DIRS)
    get_target_property(Boost_INCLUDE_DIRS Boost::headers INTERFACE_INCLUDE_DIRECTORIES)
endif()
include_directories(SYSTEM ${Boost_INCLUDE_DIRS})

# PipeWire: the capture of a screen's node and its sink monitor (Task 6). The
# daemon runs beside the server in the screen container, so only the client
# library is needed; Debian's libpipewire-0.3-dev describes itself through
# pkg-config.
find_package(PkgConfig REQUIRED)
pkg_check_modules(PipeWire REQUIRED IMPORTED_TARGET libpipewire-0.3)

# libavcodec encodes the video with the GPU (VAAPI) and the audio with libopus
# (Task 7, ADR 0015); libavfilter does the colour conversion on the GPU
# (hwupload,scale_vaapi) so the CPU never touches a YUV frame. The three are
# separate libraries with their own pkg-config files.
pkg_check_modules(LibAV REQUIRED IMPORTED_TARGET libavcodec libavfilter libavutil)

# ENet carries Moonlight's control channel on BASE_PORT + 10 (Task 9): the pads
# of a remote client, the IDR requests and the termination packet. Wolf pins the
# cgutman fork at this commit, which is plain C with its own CMakeLists; it is
# fetched rather than vendored in third_party/wolf (it is not Wolf's code).
# ENet's project() call has no version, which the policy check would warn about:
# Wolf's trick is to include a file that sets CMP0048 in the fetched project.
set(CMAKE_PROJECT_INCLUDE_BEFORE "${CMAKE_CURRENT_SOURCE_DIR}/cmake/EnableCMP0048.cmake")
FetchContent_Declare(
        enet
        GIT_REPOSITORY https://github.com/cgutman/enet
        GIT_TAG 44c85e16279553d9c052e572bcbfcd745fb74abf)
FetchContent_MakeAvailable(enet)
unset(CMAKE_PROJECT_INCLUDE_BEFORE)

add_subdirectory(third_party/wolf/moonlight-protocol)

# Wolf's RTSP parser logs through <helpers/logger.hpp>, which upstream is
# Wolf's boost-log logger. compat/ provides that one interface on std::format.
include_directories(${CMAKE_CURRENT_SOURCE_DIR}/compat)

# HTTP(S): Simple-Web-Server, the fork Wolf pins (it supports current Boost and
# lets a subclass take over the TLS accept loop, which the client-certificate
# handling needs). Header only; we bring our own Boost.Asio and OpenSSL.
FetchContent_Declare(
        simplewebserver
        GIT_REPOSITORY https://gitlab.com/ReenigneArcher/Simple-Web-Server.git
        GIT_TAG 546895a9)
# It adds its own test executables whenever BUILD_TESTING is on, which CTest's
# default turns on for us; its io test starts a server. Our own tests are added
# unconditionally, so the variable can be off while the fetch configures.
set(COUCHDOGS_BUILD_TESTING ${BUILD_TESTING})
set(BUILD_TESTING OFF CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(simplewebserver)
set(BUILD_TESTING ${COUCHDOGS_BUILD_TESTING} CACHE BOOL "" FORCE)

# mDNS: announces _nvstream._tcp so Moonlight finds the server on the LAN by
# itself. mjansson/mdns's single header mdns.h (Unlicense), pinned and used
# unmodified; what to answer is ours (src/mdns_responder.cpp, ADR 0041). Its own
# CMakeLists builds example programs: SOURCE_SUBDIR points at a folder without
# one, so only the source is fetched.
FetchContent_Declare(
        mjansson_mdns
        GIT_REPOSITORY https://github.com/mjansson/mdns.git
        GIT_TAG a569c4759bd47e0f2a7bfc4d4c19620445782806
        SOURCE_SUBDIR couchdogs-header-only)
FetchContent_MakeAvailable(mjansson_mdns)

# The app icon Moonlight asks for on /appasset and the status pill's PNGs
# (ADR 0033). They are baked into the binary the way Wolf bakes its PIN page, so
# the runtime image needs no extra file; the icon is generated from
# brand/couchdogs-boxart.svg (see brand/README.md), the words pills, the join ring, its hold frames and the mouse pointer by make_marker.py
# from stack/images/screen/pill.py.
set(BRAND_ICON ${CMAKE_CURRENT_SOURCE_DIR}/brand/couchdogs-boxart.png)
set(MARKER_ON_TV ${CMAKE_CURRENT_SOURCE_DIR}/brand/on-tv-pill.png)
set(MARKER_ON_SCREEN ${CMAKE_CURRENT_SOURCE_DIR}/brand/on-screen-pill.png)
set(MARKER_BADGE ${CMAKE_CURRENT_SOURCE_DIR}/brand/join-badge.png)
set(MARKER_MENU_WORDS ${CMAKE_CURRENT_SOURCE_DIR}/brand/menu-pill.png)
set(MARKER_MENU_BADGE ${CMAKE_CURRENT_SOURCE_DIR}/brand/menu-badge.png)
set(MARKER_POINTER ${CMAKE_CURRENT_SOURCE_DIR}/brand/pointer.png)
file(GLOB MARKER_LEAVE ${CMAKE_CURRENT_SOURCE_DIR}/brand/leave-*.png)
list(SORT MARKER_LEAVE)
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
             ${BRAND_ICON} ${MARKER_ON_TV} ${MARKER_ON_SCREEN} ${MARKER_BADGE}
             ${MARKER_MENU_WORDS} ${MARKER_MENU_BADGE} ${MARKER_POINTER} ${MARKER_LEAVE})
function(make_includable input_file output_file symbol)
    # HEX first: the bytes are a PNG, and a raw string literal in C++ source
    # cannot hold arbitrary binary safely.
    file(READ ${input_file} content HEX)
    string(REGEX REPLACE "([0-9a-f][0-9a-f])" "0x\\1," content "${content}")
    file(WRITE ${output_file}
            "// Generated from ${input_file} at configure time; do not edit.\n"
            "inline constexpr unsigned char ${symbol}[] = {${content}};\n"
            "inline constexpr unsigned long ${symbol}Size = sizeof(${symbol});\n")
endfunction()
# The progress frames are one image each, and a table so marker_art() can decode
# every frame without a symbol per file in C++.
function(make_frames_includable output_file symbol files)
    file(WRITE ${output_file} "// Generated at configure time; do not edit.\n")
    set(index 0)
    foreach(input_file ${files})
        file(READ ${input_file} content HEX)
        string(REGEX REPLACE "([0-9a-f][0-9a-f])" "0x\\1," content "${content}")
        file(APPEND ${output_file}
                "inline constexpr unsigned char ${symbol}${index}[] = {${content}};\n")
        math(EXPR index "${index} + 1")
    endforeach()
    file(APPEND ${output_file}
            "inline constexpr std::pair<const unsigned char *, unsigned long> ${symbol}Frames[] = {\n")
    set(index 0)
    foreach(input_file ${files})
        file(APPEND ${output_file} "    {${symbol}${index}, sizeof(${symbol}${index})},\n")
        math(EXPR index "${index} + 1")
    endforeach()
    file(APPEND ${output_file} "};\n")
endfunction()
make_includable(${BRAND_ICON} ${CMAKE_CURRENT_BINARY_DIR}/brand/icon.include.hpp kBrandIconPng)
make_includable(${MARKER_ON_TV} ${CMAKE_CURRENT_BINARY_DIR}/brand/marker-on-tv.include.hpp kMarkerOnTvPng)
make_includable(${MARKER_ON_SCREEN} ${CMAKE_CURRENT_BINARY_DIR}/brand/marker-on-screen.include.hpp kMarkerOnScreenPng)
make_includable(${MARKER_BADGE} ${CMAKE_CURRENT_BINARY_DIR}/brand/marker-badge.include.hpp kMarkerBadgePng)
make_includable(${MARKER_MENU_WORDS} ${CMAKE_CURRENT_BINARY_DIR}/brand/marker-menu-words.include.hpp kMarkerMenuWordsPng)
make_includable(${MARKER_MENU_BADGE} ${CMAKE_CURRENT_BINARY_DIR}/brand/marker-menu-badge.include.hpp kMarkerMenuBadgePng)
make_includable(${MARKER_POINTER} ${CMAKE_CURRENT_BINARY_DIR}/brand/pointer.include.hpp kPointerPng)
make_frames_includable(${CMAKE_CURRENT_BINARY_DIR}/brand/leave-frames.include.hpp kLeavePng "${MARKER_LEAVE}")

# Everything in src/ except the entry point, so tests can link the parts.
file(GLOB CORE_SOURCES CONFIGURE_DEPENDS ${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp)
list(REMOVE_ITEM CORE_SOURCES ${CMAKE_CURRENT_SOURCE_DIR}/src/main.cpp)
# src/ is the library's public interface: tests include <state.hpp> and later
# tasks include their own headers the same way.
if(CORE_SOURCES)
    add_library(couchdogs_core STATIC ${CORE_SOURCES})
    target_link_libraries(couchdogs_core PUBLIC wolf::moonlight simple-web-server enet PkgConfig::PipeWire PkgConfig::LibAV)
    target_include_directories(couchdogs_core PUBLIC ${CMAKE_CURRENT_SOURCE_DIR}/src)
    target_include_directories(couchdogs_core PRIVATE ${mjansson_mdns_SOURCE_DIR})
    # src/http.cpp includes the generated icon header and src/marker.cpp the two
    # marker headers (brand/*.include.hpp).
    target_include_directories(couchdogs_core PRIVATE ${CMAKE_CURRENT_BINARY_DIR})
else()
    # Nothing but main.cpp yet: Task 2 adds the first real source. An INTERFACE
    # library keeps the promised target without a placeholder file.
    add_library(couchdogs_core INTERFACE)
    target_link_libraries(couchdogs_core INTERFACE wolf::moonlight PkgConfig::PipeWire PkgConfig::LibAV)
    # INTERFACE targets reject PUBLIC, and a library with no sources has no
    # include path of its own anyway.
    target_include_directories(couchdogs_core INTERFACE ${CMAKE_CURRENT_SOURCE_DIR}/src)
endif()

add_executable(couchdogs-server src/main.cpp)
target_link_libraries(couchdogs-server PRIVATE couchdogs_core)
target_compile_options(couchdogs-server PRIVATE -Wall -Wextra)

# --- Tests -------------------------------------------------------------------

# Catch2 v3: the distribution package when there is one (Debian's catch2), the
# upstream pinned tag otherwise.
find_package(Catch2 3 QUIET)
if(NOT Catch2_FOUND)
    FetchContent_Declare(
            Catch2
            GIT_REPOSITORY https://github.com/catchorg/Catch2.git
            GIT_TAG v3.8.0)
    FetchContent_MakeAvailable(Catch2)
endif()

add_executable(server_tests
        tests/main.cpp
        tests/test_control.cpp
        tests/test_crypto.cpp
        tests/test_encode_process.cpp
        tests/test_encoder.cpp
        tests/test_http.cpp
        tests/test_key_hold.cpp
        tests/test_marker.cpp
        tests/test_mdns.cpp
        tests/test_moonlight.cpp
        tests/test_notice_frame.cpp
        tests/test_pacer.cpp
        tests/test_pair_socket.cpp
        tests/test_packetizer.cpp
        tests/test_rtsp.cpp
        tests/test_rtsp_parser.cpp
        tests/test_sessions.cpp
        tests/test_state.cpp
        tests/test_stream.cpp)
target_link_libraries(server_tests PRIVATE couchdogs_core Catch2::Catch2)
target_compile_options(server_tests PRIVATE -Wall -Wextra)
# Wolf's rtsp/parser.hpp is header-only and has unused lambda parameters; Wolf
# compiles its own code with -w, so keep its warnings from drowning ours.
target_compile_options(server_tests PRIVATE -Wno-unused-parameter)

# One ctest entry per test case when Catch2's CMake module is available (Debian's
# package installs it), otherwise the whole binary as one test.
include(Catch OPTIONAL RESULT_VARIABLE CATCH_MODULE)
if(NOT CATCH_MODULE STREQUAL "NOTFOUND" AND COMMAND catch_discover_tests)
    catch_discover_tests(server_tests)
else()
    add_test(NAME server_tests COMMAND server_tests)
endif()
