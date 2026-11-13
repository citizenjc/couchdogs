# Draft: Wolf API restarts Wolf on a non-numeric session_id

Target: games-on-whales/wolf, as an issue. Not posted; needs the owner's OK (AGENTS.md rule 6).

---

**Title:** `sessions/stop` with an empty or non-numeric `session_id` restarts Wolf

Posting `{"session_id": ""}` to `/api/v1/sessions/stop` on the API socket logs `ERROR | Unhandled exception: stoul` and the Wolf process restarts, ending every running stream. Seen on the image pinned in Couchdogs (GStreamer 1.26.7 build, November 2026). A numeric id that does not exist is handled fine (`WARN | [API] Invalid session_id`). Expected: a 400 reply with `success: false` for any id that does not parse, like the unknown-id case. The other endpoints that take `session_id` probably parse it the same way.

Side note that led us there: `GET sessions` has no `session_id` field; the id is `client_id`. Documenting that, or adding the field, would help API users.
