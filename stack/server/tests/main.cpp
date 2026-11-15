// Ported from Wolf (games-on-whales/wolf, MIT) tests/main.cpp at dfbcda0;
// changes: no Wolf log/streaming/network initialisation (the cases here need none).
#define CATCH_CONFIG_FAST_COMPILE

#include <catch2/catch_session.hpp>

int main(int argc, char *argv[]) { return Catch::Session().run(argc, argv); }
