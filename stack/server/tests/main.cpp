// Ported from Wolf (games-on-whales/wolf, MIT) tests/main.cpp at dfbcda0;
// changes: no Wolf log/streaming/network initialisation (the cases here need none),
// and `fake-encode-helper <mode>`, the child the encoder-process cases start.
#define CATCH_CONFIG_FAST_COMPILE

#include <catch2/catch_session.hpp>

#include <string>
#include <string_view>

namespace fake {
int run_fake_encode_helper(const std::string &mode);
}

int main(int argc, char *argv[]) {
  if (argc == 3 && std::string_view(argv[1]) == "fake-encode-helper") {
    return fake::run_fake_encode_helper(argv[2]);
  }
  return Catch::Session().run(argc, argv);
}
