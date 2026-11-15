// Ported from Wolf (games-on-whales/wolf, MIT) tests/testRTSP.cpp at dfbcda0;
// changes: kept the parser cases. The RTSP command and IP-matching cases became
// stack/server/tests/test_rtsp.cpp in Task 4, which rebuilt them on our own rtsp
// module (peer address instead of a fake IP, no Host-header matching).

#include <catch2/catch_test_macros.hpp>
#include <catch2/matchers/catch_matchers_string.hpp>

using Catch::Matchers::Equals;

#include <rtsp/parser.hpp>
#include <string>

using namespace std::string_literals;
using namespace rtsp;

TEST_CASE("Custom Parser", "[RTSP]") {
  SECTION("Requests") {
    SECTION("Non valid packet") {
      auto parsed = rtsp::parse("OPTIONS rtsp://10.1.2.49:48010 RTSP/1.0"); // missing CSeq
      REQUIRE(parsed.has_value() == false);
    }

    SECTION("Basic packet") {
      auto payload = "MissingNo rtsp://1.1.1.1:1234 RTSP/1.0\r\n"
                     "CSeq: 1993\r\n\r\n"s;
      auto parsed = rtsp::parse(payload).value();

      REQUIRE(parsed.type == REQUEST);
      REQUIRE(parsed.request.type == TARGET_URI);
      REQUIRE_THAT(parsed.request.cmd, Equals("MissingNo"));
      REQUIRE_THAT(parsed.request.uri.ip, Equals("1.1.1.1"));
      REQUIRE_THAT(parsed.request.uri.protocol, Equals("rtsp"));
      REQUIRE(parsed.request.uri.port == 1234);
      REQUIRE(parsed.seq_number == 1993);

      REQUIRE(parsed.options.empty());
      REQUIRE(parsed.payloads.empty());

      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }

    SECTION("Missing IP (AndroidTV)") {
      auto payload = "OPTIONS rtsp://:48010 RTSP/1.0\n"
                     "CSeq: 1\n"
                     "X-GS-ClientVersion: 14\n"
                     "Host: \n\n"s;
      auto parsed = rtsp::parse(payload).value();
      REQUIRE(parsed.type == REQUEST);
      REQUIRE(parsed.request.type == TARGET_URI);
      REQUIRE_THAT(parsed.request.cmd, Equals("OPTIONS"));
      REQUIRE_THAT(parsed.request.uri.ip, Equals(""));
      REQUIRE(parsed.request.uri.port == 48010);
      REQUIRE(parsed.seq_number == 1);

      REQUIRE(parsed.options.size() == 2);
      REQUIRE_THAT(parsed.options["X-GS-ClientVersion"], Equals("14"));
      REQUIRE_THAT(parsed.options["Host"], Equals(""));
      REQUIRE(parsed.payloads.empty());
    }

    SECTION("Stream target") {
      auto payload = "MissingNo streamid=audio/1/2/3 RTSP/1.0\r\n"
                     "CSeq: 1993\r\n\r\n"s;
      auto parsed = rtsp::parse(payload).value();

      REQUIRE(parsed.type == REQUEST);
      REQUIRE(parsed.request.type == TARGET_STREAM);
      REQUIRE_THAT(parsed.request.cmd, Equals("MissingNo"));
      REQUIRE_THAT(parsed.request.stream.type, Equals("audio"));
      REQUIRE_THAT(parsed.request.stream.params, Equals("/1/2/3"));
      REQUIRE(parsed.seq_number == 1993);

      REQUIRE(parsed.options.empty());
      REQUIRE(parsed.payloads.empty());

      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }

    SECTION("Complete packet") {
      auto payload = "OPTIONS rtsp://10.1.2.49:48010 RTSP/1.0\n"
                     "CSeq: 1\n"
                     "X-GS-ClientVersion: 14\n"
                     "Host: 10.1.2.49"
                     "\r\n\r\n"
                     "v=0\n"
                     "o=android 0 14 IN IPv4 0.0.0.0\n"
                     "s=NVIDIA Streaming Client\n"
                     "a=x-nv-video[0].clientViewportWd:1920\n"
                     "a=x-nv-video[0].clientViewportHt:1080"s;
      auto parsed = rtsp::parse(payload).value();

      REQUIRE(parsed.type == REQUEST);
      REQUIRE_THAT(parsed.request.cmd, Equals("OPTIONS"));
      REQUIRE(parsed.request.type == TARGET_URI);
      REQUIRE_THAT(parsed.request.uri.ip, Equals("10.1.2.49"));
      REQUIRE_THAT(parsed.request.uri.protocol, Equals("rtsp"));
      REQUIRE(parsed.request.uri.port == 48010);
      REQUIRE(parsed.seq_number == 1);

      // Options
      REQUIRE_THAT(parsed.options["X-GS-ClientVersion"], Equals("14"));
      REQUIRE_THAT(parsed.options["Host"], Equals("10.1.2.49"));

      // Payloads
      REQUIRE_THAT(parsed.payloads[0].second, Equals("0"));
      REQUIRE_THAT(parsed.payloads[1].second, Equals("android 0 14 IN IPv4 0.0.0.0"));
      REQUIRE_THAT(parsed.payloads[2].second, Equals("NVIDIA Streaming Client"));
      REQUIRE_THAT(parsed.payloads[3].second, Equals("x-nv-video[0].clientViewportWd:1920"));
      REQUIRE_THAT(parsed.payloads[4].second, Equals("x-nv-video[0].clientViewportHt:1080"));

      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }

    SECTION("Incomplete packet") {
      // We no longer try to parse an incomplete packet, we still want to be robust to those cases
      std::string payload = "ANNOUNCE streamid=control/13/0 RTSP/1.0\n"
                            "CSeq: 6\n"
                            "X-GS-ClientVersion: 14\n"
                            "Host: 198.51.100.227\n"
                            "Session:  DEADBEEFCAFE\n"
                            "Content-type: application/sdp\n"
                            "Content-length: 1347\n"
                            "\n"
                            "v=0\n"
                            "o=android 0 14 IN IPv4 198.51.100.227\n"
                            "s=NVIDIA Streaming Client\n"
                            "a=x-nv-video[0].clientViewportWd:1920 \n"
                            "a=x-nv-video[0].clientViewportHt:1080 \n"
                            "a=x-nv-video[0].maxFPS:60 \n"
                            "a=x-nv-video[0].packetSize:1392 \n"
                            "a=x-nv-video[0].rateControlMode:4 \n"
                            "a=x-nv-video[0].timeoutLengthMs:7000 \n"
                            "a=x-nv-video[0].framesWithInvalidRefThreshold:0 \n"
                            "a\n\n\n\n"
                            "💩🚽"; // We can now eat up all the extra rubbish at the end
      auto parsed = rtsp::parse(payload).value();
      REQUIRE_THAT(parsed.options["Content-length"], Equals("1347"));
      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }
  }

  SECTION("Response") {
    SECTION("Non valid packet") {
      auto parsed = rtsp::parse("RTSP/1.0 200 OK"); // missing CSeq
      REQUIRE(parsed.has_value() == false);
    }

    SECTION("Basic response") {
      auto payload = "RTSP/1.0 200 OK\r\n"
                     "CSeq: 123\r\n\r\n";
      auto parsed = rtsp::parse(payload).value();

      REQUIRE(parsed.type == RESPONSE);
      REQUIRE(parsed.seq_number == 123);

      REQUIRE_THAT(parsed.response.msg, Equals("OK"));
      REQUIRE(parsed.response.status_code == 200);

      REQUIRE(parsed.payloads.empty());
      REQUIRE(parsed.options.empty());

      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }

    SECTION("Complete packet") {
      auto payload = "RTSP/1.0 404 NOT OK\n"
                     "CSeq: 1\n"
                     "X-GS-ClientVersion: 14\n"
                     "Host: 10.1.2.49"
                     "\r\n\r\n"
                     "v=0\n"
                     "o=android 0 14 IN IPv4 0.0.0.0\n"
                     "s=NVIDIA Streaming Client\n"
                     "a=x-nv-video[0].clientViewportWd:1920\n"
                     "a=x-nv-video[0].clientViewportHt:1080"s;
      auto parsed = rtsp::parse(payload).value();

      REQUIRE(parsed.type == RESPONSE);
      REQUIRE_THAT(parsed.response.msg, Equals("NOT OK"));
      REQUIRE(parsed.response.status_code == 404);
      REQUIRE(parsed.seq_number == 1);

      // Options
      REQUIRE_THAT(parsed.options["X-GS-ClientVersion"], Equals("14"));
      REQUIRE_THAT(parsed.options["Host"], Equals("10.1.2.49"));

      // Payloads
      REQUIRE_THAT(parsed.payloads[0].second, Equals("0"));
      REQUIRE_THAT(parsed.payloads[1].second, Equals("android 0 14 IN IPv4 0.0.0.0"));
      REQUIRE_THAT(parsed.payloads[2].second, Equals("NVIDIA Streaming Client"));
      REQUIRE_THAT(parsed.payloads[3].second, Equals("x-nv-video[0].clientViewportWd:1920"));
      REQUIRE_THAT(parsed.payloads[4].second, Equals("x-nv-video[0].clientViewportHt:1080"));

      // Round trip
      REQUIRE(rtsp::to_string(parsed) == rtsp::to_string(rtsp::parse(rtsp::to_string(parsed)).value()));
    }
  }
}
