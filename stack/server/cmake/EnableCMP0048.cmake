# Copied from Wolf (games-on-whales/wolf, MIT) cmake/EnableCMP0048.cmake at dfbcda0;
# changes: a note on what it is for, the body is Wolf's.
#
# Before a fetched dependency's CMakeLists runs, CMAKE_PROJECT_INCLUDE_BEFORE
# includes this file in that directory's scope, so its project() call is not
# warned about under CMP0048. Wolf needed it for ENet (its own CMakeLists calls
# project() without a version); the setting is unset again right after the fetch.
cmake_policy(SET CMP0048 NEW)
