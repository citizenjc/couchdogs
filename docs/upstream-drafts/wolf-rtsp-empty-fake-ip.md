# Draft (not posted): API session with empty `rtsp_fake_ip` takes other clients' RTSP SETUP

Target: games-on-whales/wolf. Found 2026-11-14 at `dfbcda0` (beta).

A session added through `POST /api/v1/sessions/add` with `rtsp_fake_ip: ""` is matched to every RTSP SETUP and ANNOUNCE from any client: `rtsp/net.hpp` compares `session.rtsp_fake_ip == packet.request.uri.ip`, and `uri.ip` is empty for `streamid=` requests. The next Moonlight client then gets that session's ports, ping payload and ENet secret, its control packets fail to decrypt ("EVP_DecryptFinal_ex failed" floods), its disconnect pauses the API session, and Wolf's memory grew to 4 GB in about 14 s until the OOM killer stopped it.

Suggested fix: skip sessions with an empty `rtsp_fake_ip` in that match, or have `sessions/add` generate one when empty (as `create_stream_session` does).

Workaround on the caller side: send a random non-empty `rtsp_fake_ip`.
