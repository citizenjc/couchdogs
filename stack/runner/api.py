#!/usr/bin/env python3
"""The runner's HTTP side: the shell's API, Home Assistant control, the 1 s loop.

Internal API, for the shell and padd inside the compose network (not
published there, no token; also on the host's loopback only, as
RUNNER_HOST_PORT, for our own server on the host network):

  GET  /home                          the apps for the page (Runner.state),
                                      plus "join": the screens the TV can show
                                      [{screen, title, front_title,
                                      away_minutes}], "joined": the device
                                      the TV shows, or null; "watchers": the
                                      devices joined to the TV, [{screen,
                                      title}]; "joinable": whether others may
                                      join the TV; "tv": true;
                                      "settings" ({group_by_kind, clock,
                                      voice_languages, button_labels}) and
                                      "about" ({version, revision?,
                                      web: {port, address}}) on the TV, for the
                                      Settings page (ADR 0029)
                                      The TV also says "controller": null while
                                      the host has any input paired over
                                      Bluetooth or plugged in by USB, else
                                      {state: "looking" | "pairing" | "off",
                                      name} (ADR 0038 amendment); null too
                                      until the runner has read BlueZ and
                                      heard from padd, so a restart is quiet.
                                      A device's home never has it
                                      Each app also says "paused": frozen by the
                                      runner because nobody has seen it for
                                      10 s (ADR 0037; the home's badge says
                                      "Paused")
  POST /home                          shell in front (Guide, from padd); ends
                                      showing a device, and toasts what is
                                      still running there (ADR 0033 amendment)
  POST /join {screen}                 the TV shows that device's screen and
                                      its pads play there (M6c step 2)
  POST /unshare {screen}              that device stops watching the TV: the
                                      TV goes Home as POST /home does, and the
                                      device is told (M6c)
  POST /notify {op, ...}              one status pill notice on that screen
                                      (ADR 0033): a toast, badge, progress,
                                      level, listen, pick, menu, cancel or
                                      clear, as the pill's drawer takes
                                      it. {} shown false when no drawer is there.
                                      Never an error: a notice is a courtesy
  POST /volume {change}               up, down or mute: the TV's own sound
                                      (ADR 0038), shown in the TV's pill
  POST /inputs {pads, keys, screens}  how many of the host's own pads and
                                      keyboards padd holds, and the inputs
                                      playing on each screen ({screen:
                                      [{kind, player, battery, charging,
                                      family}]}, ADR 0038 amendment; a pad's
                                      family labels its buttons, ADR 0046),
                                      every home shows
                                      its own, and the TV's dim pad shows
                                      only while both counts are zero and
                                      nothing is paired over Bluetooth
  POST /local {pads, keys}            the counts alone, from a padd older
                                      than /inputs (no inputs listed)
  GET  /bluetooth                     {available, problem, scanning, devices:
                                      [{address, name, kind, paired, connected,
                                      battery, state}]}: the household's Bluetooth
                                      through the host's BlueZ (ADR 0038)
  POST /bluetooth {op, address?}      scan (look for a minute), pair,
                                      disconnect or forget a listed device;
                                      the list after it.
                                      Also under /screens/<device>/bluetooth
  POST /voice {}                      a remote with a mic is ready (the voice
                                      service): Settings shows Voice search
  POST /settings {joinable}           true | false: "Others can join this screen"
                                      (ADR 0027); off ends the joins there.
                                      {group_by_kind}, {clock: "24h"|"12h"},
                                      {voice_languages: ["en", "pt"]} and
                                      {button_labels: "auto"|"xbox"|
                                      "playstation"|"nintendo"} are the
                                      household's, from any home (a device's
                                      change is toasted on the TV, ADR 0029);
                                      any of them answers that screen's home
                                      {picture_size: "3840x2160"}: the TV's
                                      only, alone; a size the TV offers;
                                      restarts screen-tv (ADR 0034)
  POST /launch {app_id, confirm_stop?, own?}
                                      {"started"} | {"front"} | {"needs_stop": [ids],
                                      "stop_on": {id: where it runs}};
                                      409 {"error", "busy": {screen, title, join, own}}
                                      when the app runs on another screen
  POST /stop   {app_id}               the apps after the stop

  GET  /store                         the catalogue: every recipe with a store
                                      block, its state, progress and error, the
                                      plain `uses` lines from the recipe and
                                      `store_error` (the household's line when
                                      the last fetch failed, else null)
  GET  /store/icon/<id>               that app's icon from the verified cache,
                                      content type from its extension; 404 for
                                      an id the index does not list
  POST /store/install {app_id}        202 {"queued"}; 507 no disk space, 400 an
                                      app that cannot install
  POST /store/remove  {app_id}        {"removed"}; 409 while it runs on any
                                      screen or is installing. The image
                                      only: never volumes or household folders

Typing from the LAN page (ADR 0038; the web service calls these):

  GET  /typing                        {"screens": [{screen, title}]}: the TV
                                      first (when there is one), then every
                                      open device screen; test screens never
  POST /type {screen, text}           text into the app in front there,
                                      through its couchdogs-input socket; a
                                      newline is Enter. {"sent": n}
  POST /type {screen, key}            one press of enter, backspace, tab,
                                      escape, left, up, right or down; 404 a
                                      screen not open, 409 one not taking input

The voice service (Task 7) asks where to type and in which languages:

  GET  /voice                         {"languages": ["en", "pt"]}: the
                                      household's Whisper codes in its order,
                                      empty for any language

The household (M7c; the web service and the shells call these):

  GET  /household                     {"wizard", "watch": [card], "play": [card],
                                      "web_port", "web_url"?}; the lists only
                                      while the wizard is due
  POST /household/code                {"code": "123456", "expires_in": <s left in
                                      this minute>, "address", "last_login"};
                                      opens the window a typed code works in and
                                      says when a browser last signed in (ADR
                                      0031)
  POST /household/login {code}        {"token"}; 401 a wrong code, or one typed
                                      while no screen shows a code. A right
                                      code is used up by that sign-in
  POST /household/session {token}     {} or 401
  POST /household/signout {page?}     {}; a new secret, so every session ends.
                                      From the TV's shell, or the LAN page with
                                      {"page": true}; every other home is told
  POST /household/wizard {apps}       {"queued": [ids]}; 400 before any change,
                                      409 when no longer due
  GET  /screens/<device>/household    as the bare path, from a device's shell:
  POST /screens/<device>/household/code|wizard|signout
                                      the wizard opens on whichever home is
                                      first while it is due, TV or device (a
                                      household may have no TV); no screen
                                      needed. Login and session stay bare (the
                                      web service's)

A remote device's own screen (M6a, screens.py; the server calls these):

  POST /screens {device,width,height,fps,name?,test?}
                                      {"screen", "pipewire"} once the screen
                                      streams (up to 30 s), else 503 with the
                                      screen left running for a retry; name
                                      (the paired client's) titles it on the
                                      TV; test true opens a screen no join
                                      list shows and nothing may join
  POST /screens/<device>/release      stop it after SCREEN_IDLE_MINUTES unused
  GET  /screens/<device>/home         that screen's apps, with "settings",
                                      "about", "watchers" (the screens watching
                                      it) and "name" (this device's, for its
                                      Settings page, ADR 0029)
  POST /screens/<device>/home|launch|stop
                                      as above, on that screen; home also
                                      ends the device's join
  POST /screens/<device>/join {screen}
                                      the device sees and plays on that screen:
                                      "tv" or another device's (M6c step 1,
                                      ADR 0025); 409 when it does not take joins
  POST /screens/<device>/unshare {screen}
                                      that screen stops the watcher in `screen`
                                      ("tv" or a device): it goes back to its
                                      own screen as its own Home would, and is
                                      told "<name> stopped sharing"; a watcher
                                      that already left changes nothing (M6c)
  POST /screens/<device>/settings {joinable|group_by_kind|clock|voice_languages|button_labels}
                                      as the bare path, for that screen; a
                                      household change also toasts the TV
  POST /screens/<device>/notify       as the bare /notify, for that screen
  POST /screens/<device>/menu         {} opens the menu on that device: the
                                      join ring's (Back, Leave, then Close <App>
                                      when the joined screen has one in front),
                                      or on its own screen the touch-only one
                                      (Back, Home, then Close <App>; ADR 0048,
                                      0049); {"item":
                                      "back"|"leave"|"close"|"home"|"dismiss"}
                                      does that item or clears the menu, and
                                      answers that device's home (ADR 0033)
  GET  /screens/<device>/source       {"screen", "pipewire", "front"} the
                                      device's stream shows, and the app in
                                      front of its own screen or null; the
                                      server polls it
  GET  /screens/<device>/store        the household's store, from any screen
  GET  /screens/<device>/store/icon/<id>  the same icon as /store/icon/<id>
  POST /screens/<device>/store/install|remove
                                      as the bare paths; no open screen needed

The bare paths are the TV's. An install with no TV (TV=off in .env, ADR 0032)
has no TV shell, so those answer 404 "this install has no TV": its homes are
the device ones, with the household, store and wizard calls they already use.
The control API is off there too: there is no TV screen to restart.

Control API for Home Assistant (ADR 0006 semantics, carried over from the TV
supervisor as ADR 0013 says): only when TV_CONTROL_TOKEN is set and at least
MIN_TOKEN characters, every call with "Authorization: Bearer <token>",
published on TV_CONTROL_PORT:

  GET  /status       {"front", "apps_running", "screen": "up" | "down"}
  POST /restart      restart the screen container (202)
  POST /home         shell in front
  POST /stop-front   stop the app in front (202; stopping waits up to 15 s
                     for the app to write its config, longer than Home
                     Assistant waits for an answer)

A RunnerError is something to tell the person on the couch: 400 with
{"error": message}. An InstallError is the installer's answer, with its own
status (507 disk, 400 bad build). Anything else is a bug: 500, traceback in
the log.
"""
import hmac
import json
import os
import re
import sys
import threading
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from dockerapi import Docker, DockerError
from focus import Screen
import storeindex
from bluetooth import ADDRESS as BT_ADDRESS, Bluetooth
from install import DEFAULT_STATE_DIR, InstallError, Installer
from runner import (APPS_DIR, HouseholdConflict, PaddClient, Runner, RunnerBusy, RunnerError, StoreBusy,
                    WrongCode, log, tv_on)
from screens import (SCREENS_DIR, TV_SCREEN, NoSuchScreen, ScreenError, ScreenNotReady, Screens,
                     ScreenUnavailable, input_socket)

MIN_TOKEN = 16
SCREEN_CONTAINER = TV_SCREEN
RECONCILE_EVERY = 1.0  # s
MAX_BODY = 64 * 1024
HOUSEHOLD_POSTS = ("/household/code", "/household/login", "/household/signout",
                   "/household/session", "/household/wizard")
# A device screen's size and rate: Moonlight's own range, with room to spare.
# Anything else is a bad request, not a container to start.
MAX_DIM = 8192
MAX_FPS = 240
# /screens/<device>/<action>; the bare paths are the TV's. The store's two
# steps carry a second segment (store/install, store/remove).
SCREEN_PATH = re.compile(
    r"^/screens/([^/]+)(?:/(release|home|launch|stop|join|unshare|notify|menu|source|settings|store)"
    r"(?:/(install|remove))?)?$")
# A device shell's icon request: its RUNNER_URL ends in /screens/<device>, and
# the icons are the household's, so the device part only has to be there.
SCREEN_ICON_PATH = re.compile(r"^/screens/[^/]+/store/icon/(.+)$")
# Bluetooth is the household's: any home's Settings card reaches the same one.
BLUETOOTH_PATH = re.compile(r"^(?:/screens/[^/]+)?/bluetooth$")
# A device shell's household calls (its RUNNER_URL ends in /screens/<device>).
SCREEN_HOUSEHOLD_PATH = re.compile(r"^/screens/([^/]+)/household(?:/(code|wizard|signout))?$")


def reconcile_forever(runner: Runner, stop: threading.Event, every: float = RECONCILE_EVERY):
    """Call runner.reconcile() every `every` s until `stop` is set.

    This loop brings the TV back to the shell when an app dies, so no error
    may end it: log and try again on the next tick. Device screens have their
    own loop (`screens_forever`): their idle stops wait 15 s per container, and
    the TV must not wait for them.
    """
    while not stop.wait(every):
        try:
            runner.reconcile()
        except Exception:  # noqa: BLE001
            log("reconcile failed, retrying in 1 s:\n" + traceback.format_exc().rstrip())


def screens_forever(screens: Screens, stop: threading.Event, every: float = RECONCILE_EVERY):
    """Call screens.reconcile() every `every` s until `stop` is set.

    Apart from the TV's loop: one device's idle stop (up to 15 s per container)
    or a slow `docker exec` in one screen must not delay the TV's Home and
    front refresh, and the reverse.
    """
    while not stop.wait(every):
        try:
            screens.reconcile()
        except Exception:  # noqa: BLE001  same: the TV must keep its loop
            log("device screens failed, retrying in 1 s:\n" + traceback.format_exc().rstrip())


class _Handler(BaseHTTPRequestHandler):
    def reply(self, code: int, body: dict):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_bytes(self, code: int, data: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        # An SVG an <img> shows cannot script, but a browser that guessed
        # another type might: say the type and mean it.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def body(self) -> dict | None:
        """The JSON object sent, or None after answering 400."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_BODY:  # -1 would read until the client closes
                raise ValueError("bad Content-Length")
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("not an object")
            return body
        except ValueError:
            self.reply(400, {"error": 'expected {"app_id": ...}'})
            return None

    def call(self, fn, code: int = 200):
        try:
            self.reply(code, fn())
        except RunnerBusy as e:
            self.reply(409, {"error": str(e), "busy": e.busy})
        except (StoreBusy, HouseholdConflict) as e:
            self.reply(409, {"error": str(e)})
        except WrongCode as e:
            self.reply(401, {"error": str(e)})
        except InstallError as e:
            # The installer picked the status (507 disk, 400 bad build) so the
            # household hears what to do, not "internal error".
            self.reply(e.code, {"error": e.message})
        except NoSuchScreen as e:
            self.reply(404, {"error": str(e)})
        except ScreenUnavailable as e:
            self.reply(409, {"error": str(e)})
        except ScreenNotReady as e:
            # The screen runs; it is just not streaming yet. A retry reuses it.
            self.reply(503, {"error": str(e)})
        except (RunnerError, ScreenError) as e:
            self.reply(400, {"error": str(e)})
        except Exception as e:  # noqa: BLE001  the caller must still hear about it
            traceback.print_exc()
            self.reply(500, {"error": f"internal error ({e.__class__.__name__}), see the runner log"})

    def open_screen(self, registry: Screens):
        """POST /screens: start (or reuse) the device's own screen."""
        body = self.body()
        if body is None:
            return
        device = body.get("device")
        size = [body.get(k) for k in ("width", "height")]
        fps = body.get("fps")
        if (not isinstance(device, str)
                or not all(_positive_int(v, MAX_DIM) for v in size)
                or not _positive_int(fps, MAX_FPS)):
            return self.reply(400, {"error": 'expected {"device", "width", "height", "fps"}'})
        width, height = size
        name = body.get("name")  # odd values are dropped, not refused
        test = body.get("test") is True  # the same: only true opens a test screen
        self.call(lambda: registry.open(device, width, height, fps, name=name, test=test))

    def household(self, runner: Runner, path: str):
        """POST /household/code|login|session|wizard.

        Sign-out is not here: it is the household's, and it tells every other
        home (screens.Screens.signout), so do_POST sends it there.
        """
        body = self.body()
        if body is None:
            return
        if path == "/household/code":
            # `last_login` (optional) is what the asking card last saw: a poll
            # after a newer sign-in must not reopen the used code's window.
            return self.call(lambda: runner.household_code(body.get("last_login")))
        if path == "/household/wizard":
            return self.call(lambda: runner.household_wizard(body.get("apps")))
        if path == "/household/session":
            return self.call(lambda: runner.household_session(body.get("token")))
        code = body.get("code")
        if not isinstance(code, str):
            return self.reply(400, {"error": 'expected {"code": "123456"}'})
        self.call(lambda: runner.household_login(code))

    def notify_screen(self, registry: Screens, screen: str):
        """POST /notify and /screens/<device>/notify: one pill notice (ADR
        0033). Answers {"shown": bool}; never 4xx, because a notice must never
        make a caller (or the join it announces) fail."""
        body = self.body()
        if body is None:
            return
        return self.call(lambda: {"shown": registry.notify(screen, body)})

    def screen_action(self, registry: Screens, device: str, action: str):
        """POST /screens/<device>/release|home|launch|stop|join|unshare|menu|settings."""
        if action == "release":
            return self.call(lambda: registry.release(device))
        if action == "notify":
            return self.notify_screen(registry, device)
        if action == "home":
            return self.call(lambda: registry.go_home(device))
        body = self.body()
        if body is None:
            return
        if action == "settings":
            return self.call(lambda: registry.set_settings(device, body))
        if action == "menu":
            # {} opens it; {"item"} carries one out or dismisses it. A value
            # that is not a string is a ScreenError, so a junk body is a 400.
            return self.call(lambda: registry.menu(device, body.get("item")))
        if action in ("join", "unshare"):
            screen = body.get("screen")
            if not isinstance(screen, str):
                return self.reply(400, {"error": 'expected {"screen": ...}'})
            if action == "join":
                return self.call(lambda: registry.join(device, screen))
            return self.call(lambda: registry.unshare(device, screen))
        app_id = _app_id(body)
        if app_id is None:
            return self.reply(400, {"error": 'expected {"app_id": ...}'})
        if action == "launch":
            confirm = body.get("confirm_stop") is True
            own = body.get("own") is True
            return self.call(lambda: registry.launch(device, app_id, confirm_stop=confirm, own=own))
        self.call(lambda: registry.runner(device).stop(app_id))

    def screen_store(self, registry: Screens, device: str, action: str | None):
        """GET /screens/<device>/store and POST .../store/install|remove.

        The store is the household's: the device is checked like every screen
        path, but its screen need not be running.
        """
        if action is None:
            return self.call(lambda: registry.store(device))
        body = self.body()
        if body is None:
            return
        app_id = _app_id(body)
        if app_id is None:
            return self.reply(400, {"error": 'expected {"app_id": ...}'})
        if action == "install":
            return self.call(lambda: registry.install(device, app_id), 202)
        self.call(lambda: registry.remove_app(device, app_id))


def make_api(runner: Runner, host: str, port: int, screens: Screens | None = None,
             bluetooth: Bluetooth | None = None) -> ThreadingHTTPServer:
    # Built on first use, so a caller that only has a runner still serves the
    # TV paths (tests); main() passes the real one.
    state = {"screens": screens}

    def registry() -> Screens:
        if state["screens"] is None:
            state["screens"] = Screens(runner.env, runner.docker, runner.padd, clock=runner.clock,
                                       budget_lock=runner._budget_lock, tv=runner,
                                       installer=runner.installer, bluetooth=bluetooth)
        return state["screens"]

    class Handler(_Handler):
        def do_GET(self):
            if self.path == "/home":
                return self.call(lambda: registry().tv_home())
            if self.path == "/store":
                return self.call(runner.store)
            if self.path.startswith("/store/icon/"):
                return self.store_icon(self.path[len("/store/icon/"):])
            icon = SCREEN_ICON_PATH.match(self.path)
            if icon:
                return self.store_icon(icon.group(1))
            if self.path == "/typing":
                return self.call(lambda: registry().typing_screens())
            if self.path == "/voice":
                # The voice service's languages: read from the household file,
                # so a change on any home reaches it on its next request.
                return self.reply(200, {"languages": registry().settings.voice_languages()})
            if BLUETOOTH_PATH.match(self.path):
                return self.bluetooth_call(lambda: bluetooth.view())
            if self.path == "/household":
                return self.call(runner.household_view)
            household = SCREEN_HOUSEHOLD_PATH.match(self.path)
            if household and household.group(2) is None:
                device = household.group(1)
                return self.call(lambda: registry().household(device).household_view())
            match = SCREEN_PATH.match(self.path)
            if match and match.group(2) in (None, "home"):
                device = match.group(1)
                return self.call(lambda: registry().home(device))
            if match and match.group(2) == "source":
                device = match.group(1)
                return self.call(lambda: registry().source(device))
            if match and match.group(2) == "store" and match.group(3) is None:
                device = match.group(1)
                return self.call(lambda: registry().store(device))
            self.reply(404, {"error": "not found"})

        def bluetooth_call(self, fn):
            if bluetooth is None:
                return self.reply(200, {"available": False, "problem": "no Bluetooth on this machine",
                                        "scanning": False, "devices": []})
            try:
                self.reply(200, fn())
            except ValueError as e:  # a bad or unknown address
                self.reply(400, {"error": str(e)})
            except LookupError as e:  # BlueZ said no
                self.reply(409, {"error": str(e)})

        def bluetooth_post(self):
            body = self.body()
            if body is None:
                return
            op, address = body.get("op"), body.get("address")
            if op == "scan":
                return self.bluetooth_call(lambda: bluetooth.scan())
            if op == "pair":
                return self.bluetooth_call(lambda: bluetooth.pair(address))
            if op == "forget":
                return self.bluetooth_call(lambda: bluetooth.forget(address))
            if op == "disconnect":
                return self.bluetooth_call(lambda: bluetooth.disconnect(address))
            self.reply(400, {"error": 'expected {"op": "scan" | "pair" | "disconnect" | "forget"}'})

        def store_icon(self, raw: str):
            """An icon the verified index lists: the id, never a path."""
            found = runner.icon(urllib.parse.unquote(raw))
            if found is None:
                return self.reply(404, {"error": "no such icon"})
            data, ctype = found
            self.send_bytes(200, data, ctype)

        def do_POST(self):
            if self.path == "/home":  # no body needed
                return self.call(lambda: registry().tv_go_home())
            if self.path == "/screens":
                return self.open_screen(registry())
            match = SCREEN_PATH.match(self.path)
            if match and match.group(2) == "store":
                return self.screen_store(registry(), match.group(1), match.group(3))
            if match and match.group(2) not in (None, "source"):
                return self.screen_action(registry(), match.group(1), match.group(2))
            if self.path in HOUSEHOLD_POSTS:
                if self.path == "/household/signout":
                    # The TV's shell and the LAN page share this path; the page
                    # says so, so the other homes hear who it was.
                    body = self.body()
                    if body is None:
                        return
                    by = None if body.get("page") is True else "tv"
                    return self.call(lambda: registry().signout(by))
                return self.household(runner, self.path)
            household = SCREEN_HOUSEHOLD_PATH.match(self.path)
            if household and household.group(2) is not None:
                device, action = household.group(1), household.group(2)
                if action == "signout":
                    return self.call(lambda: registry().signout(device))
                try:
                    owner = registry().household(device)
                except (RunnerError, ScreenError) as e:
                    return self.reply(400, {"error": str(e)})
                return self.household(owner, "/household/" + action)
            if self.path == "/voice":
                # The voice service had a remote with a mic ready: from now on
                # Settings shows Voice search on every home.
                try:
                    registry().settings.set_voice_remote()
                except OSError as e:
                    return self.reply(500, {"error": str(e)})
                return self.reply(200, {"voice_remote": True})
            if self.path == "/notify":
                return self.notify_screen(registry(), "tv")
            if BLUETOOTH_PATH.match(self.path):
                return self.bluetooth_post()
            if self.path == "/volume":
                body = self.body()
                if body is None:
                    return
                return self.call(lambda: registry().volume(body.get("change")))
            if self.path == "/local":
                body = self.body()
                if body is None:
                    return
                pads, keys = body.get("pads"), body.get("keys")
                if not (_non_negative_int(pads) and _non_negative_int(keys)):
                    return self.reply(400, {"error": 'expected {"pads": n, "keys": n}'})
                return self.call(lambda: registry().set_local(pads, keys))
            if self.path == "/inputs":
                body = self.body()
                if body is None:
                    return
                pads, keys = body.get("pads"), body.get("keys")
                screens = _inputs(body.get("screens"))
                if not (_non_negative_int(pads) and _non_negative_int(keys)) or screens is None:
                    return self.reply(400, {"error": 'expected {"pads": n, "keys": n, "screens": {...}}'})
                return self.call(lambda: registry().set_inputs(pads, keys, screens))
            if self.path == "/type":
                body = self.body()
                if body is None:
                    return
                screen = body.get("screen")
                if not isinstance(screen, str):
                    return self.reply(400, {"error": 'expected {"screen": ...}'})
                return self.call(lambda: registry().type_into(screen, body))
            if self.path not in ("/launch", "/stop", "/join", "/unshare", "/settings",
                                 "/store/install", "/store/remove"):
                return self.reply(404, {"error": "not found"})
            body = self.body()
            if body is None:
                return
            if self.path == "/settings":  # the TV's own screen, and the household
                return self.call(lambda: registry().set_settings("tv", body))
            if self.path == "/join":
                screen = body.get("screen")
                if not isinstance(screen, str):
                    return self.reply(400, {"error": 'expected {"screen": ...}'})
                return self.call(lambda: registry().tv_join(screen))
            if self.path == "/unshare":
                # The TV's home stops a device watching it (M6c).
                screen = body.get("screen")
                if not isinstance(screen, str):
                    return self.reply(400, {"error": 'expected {"screen": ...}'})
                return self.call(lambda: registry().unshare("tv", screen))
            if self.path in ("/store/install", "/store/remove"):
                app_id = _app_id(body)
                if app_id is None:
                    return self.reply(400, {"error": 'expected {"app_id": ...}'})
                if self.path == "/store/install":
                    return self.call(lambda: runner.install(app_id), 202)
                return self.call(lambda: runner.remove_app(app_id))
            if not runner.tv_present:
                # The bare /launch and /stop are the TV shell's (ADR 0032): with
                # no TV an app started here would have no screen to show on.
                return self.reply(404, {"error": "this install has no TV"})
            app_id = _app_id(body)
            if app_id is None:
                return self.reply(400, {"error": 'expected {"app_id": ...}'})
            if self.path == "/launch":
                confirm = body.get("confirm_stop") is True
                own = body.get("own") is True
                return self.call(lambda: registry().launch("tv", app_id, confirm_stop=confirm, own=own))
            self.call(lambda: runner.stop(app_id))

        def log_message(self, fmt, *args):
            # The page polls GET /home every few seconds: log only actions.
            if self.command != "GET":
                log(f"api: {self.command} {self.path.split('?')[0]}")

    return ThreadingHTTPServer((host, port), Handler)


def _positive_int(value, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= most


def _non_negative_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


INPUT_KINDS = ("pad", "remote", "keyboard", "mouse")
PAD_FAMILIES = ("xbox", "playstation", "nintendo")
# The most players a screen draws. padd caps its own numbering at the same
# number; a stray 17th entry must not blank every home's indicator.
MAX_PLAYERS = 16


def _input_item(item) -> tuple[dict | None, str]:
    """One checked input for the shell, or None and why it was dropped."""
    if not isinstance(item, dict):
        return None, "not an object"
    kind = item.get("kind")
    if kind not in INPUT_KINDS:
        return None, f"kind {kind!r}"
    player, battery = item.get("player"), item.get("battery")
    if player is not None and not (_non_negative_int(player) and player <= MAX_PLAYERS):
        return None, f"player {player!r}"
    if battery is not None and not (_non_negative_int(battery) and battery <= 100):
        return None, f"battery {battery!r}"
    entry = {"kind": kind, "player": player, "battery": battery,
             "charging": item.get("charging") is True}
    # A pad's face-button family, for the shell's labels (ADR 0046).
    family = item.get("family")
    if family is not None:
        if kind != "pad" or family not in PAD_FAMILIES:
            return None, f"family {family!r}"
        entry["family"] = family
    # A host pad's Bluetooth address, for the BlueZ battery; the registry
    # drops it before any home is built.
    address = item.get("address")
    if address is not None:
        if not (isinstance(address, str) and BT_ADDRESS.match(address)):
            return None, f"address {address!r}"
        entry["address"] = address
    return entry, ""


def _inputs(screens) -> dict[str, list[dict]] | None:
    """padd's per-screen inputs, checked and rebuilt field by field (the
    shell draws them), or None when the outer shape is wrong.

    One bad or over-cap entry is dropped and logged, and the rest of the
    report is kept: rejecting the whole body used to blank every home's
    indicator and drop Automatic button labels to Xbox for one stray pad.
    """
    if not isinstance(screens, dict) or len(screens) > 64:
        return None
    out: dict[str, list[dict]] = {}
    for screen, items in screens.items():
        if not isinstance(screen, str) or not isinstance(items, list) or len(items) > 32:
            return None
        clean = []
        for item in items:
            entry, why = _input_item(item)
            if entry is None:
                log(f"inputs: dropped a {screen} input ({why})")
                continue
            clean.append(entry)
        out[screen] = clean
    return out


def _app_id(body: dict) -> str | None:
    """The app id in a request body, or None when it is missing or junk."""
    app_id = body.get("app_id")
    if not isinstance(app_id, (str, int)) or isinstance(app_id, bool) or app_id == "":
        return None
    return str(app_id)


def _in_background(what: str, fn):
    def run():
        try:
            fn()
        except Exception as e:  # noqa: BLE001  nobody waits for the answer: log it
            log(f"control: {what} failed: {e}")
    threading.Thread(target=run, daemon=True).start()


def make_control(runner: Runner, docker: Docker, env) -> ThreadingHTTPServer | None:
    """The Home Assistant API, or None (nothing listening) without a usable token."""
    if not tv_on(env):
        # Every route here restarts, homes or stops the TV's screen (ADR 0032).
        log("control: off (this install has no TV)")
        return None
    token = env.get("TV_CONTROL_TOKEN", "")
    if not token:
        log("control: off (set TV_CONTROL_TOKEN to enable)")
        return None
    if len(token) < MIN_TOKEN:
        log(f"control: off, TV_CONTROL_TOKEN is too short (at least {MIN_TOKEN} characters)")
        return None
    expected = f"Bearer {token}".encode()

    def status() -> dict:
        running = [a["id"] for a in runner.state()["apps"] if a["running"]]
        return {"front": runner.front(), "apps_running": running,
                "screen": "up" if runner.screen.ready() else "down"}

    def restart() -> dict:
        _in_background("restart", lambda: docker.restart(SCREEN_CONTAINER))
        return {"restarting": SCREEN_CONTAINER}

    def home() -> dict:
        runner.go_home()
        return status()

    class Handler(_Handler):
        def allowed(self) -> bool:
            got = self.headers.get("Authorization", "").encode()
            if hmac.compare_digest(got, expected):
                return True
            self.reply(401, {"error": "unauthorized"})
            return False

        def do_GET(self):
            if not self.allowed():
                return
            if self.path == "/status":
                return self.call(status)
            self.reply(404, {"error": "not found"})

        def do_POST(self):
            if not self.allowed():
                return
            if self.path == "/restart":
                return self.call(restart, 202)
            if self.path == "/home":
                return self.call(home)
            if self.path == "/stop-front":
                front = runner.front()
                if front is None:
                    return self.reply(200, {"stopping": None})
                _in_background(f"stop {front}", lambda: runner.stop(front))
                return self.reply(202, {"stopping": front})
            self.reply(404, {"error": "not found"})

        def log_message(self, fmt, *args):  # one short line, never headers (the token)
            log(f"control: {self.command} {self.path.split('?')[0]} from {self.client_address[0]}")

    bind = env.get("TV_CONTROL_BIND", "0.0.0.0")
    port = int(env.get("TV_CONTROL_PORT", "8960"))
    server = ThreadingHTTPServer((bind, port), Handler)
    log(f"control: listening on {bind}:{server.server_address[1]}")
    return server


def missing_mounts(state_dir, apps_dir):
    """A message naming the household folder that is not mounted, or None.

    Docker makes a missing bind source as root, and a runner without
    DATA_DIR/runner would lose the sign-in code's key and the settings on the
    next restart, so it refuses to start instead.
    """
    for path, what in ((state_dir, "DATA_DIR/runner"), (apps_dir, "DATA_DIR/apps")):
        if not os.path.isdir(path):
            return (f"{path} is not a folder: the runner must mount {what} "
                    "(run ./couchdogs setup, check DATA_DIR in .env)")
    return None


def main():
    env = dict(os.environ)
    problem = missing_mounts(env.get("STATE_DIR") or DEFAULT_STATE_DIR, env.get("APPS_DIR") or APPS_DIR)
    if problem:
        log(f"cannot start: {problem}")
        sys.exit(2)
    docker = Docker()
    padd = PaddClient(env.get("PADD_URL") or "http://padd:8990")
    budget_lock = threading.Lock()
    # One installer and one store index for the household: the TV's runner and
    # every device runner share the queue and the cache, so an app installs
    # once and one fetch serves every screen.
    store = storeindex.StoreIndex(env)
    installer = Installer(env, docker, store=store)
    try:
        runner = Runner(env, docker, Screen(env.get("DISPLAY") or ":0"), padd,
                        budget_lock=budget_lock, installer=installer, store=store,
                        input_socket=input_socket(
                            env, Path(env.get("SCREENS_DIR") or SCREENS_DIR), "tv"))
        screens = Screens(env, docker, padd, budget_lock=budget_lock, tv=runner,
                          installer=installer)
    except RunnerError as e:
        log(f"cannot start: {e}")
        sys.exit(2)
    control = make_control(runner, docker, env)
    if control is not None:
        threading.Thread(target=control.serve_forever, daemon=True).start()
    if runner.has_screen:
        threading.Thread(target=reconcile_forever, args=(runner, threading.Event()), daemon=True).start()
    else:
        # No TV (ADR 0032): there is no screen to keep up, and no page that
        # would show one. The household, the store and every device home are
        # served by the same runner (screens_forever below does the devices).
        log("no TV: the household runs without a screen")
    threading.Thread(target=screens_forever, args=(screens, threading.Event()), daemon=True).start()
    # The first store fetch, on its own thread and after the loops above: a
    # slow or unreachable registry and cosign must never keep the TV's home,
    # its reconcile or a device screen waiting. The cache serves meanwhile,
    # and the retry loop keeps trying without anyone opening the Store.
    threading.Thread(target=runner.storeindex.retry_forever,
                     args=(threading.Event(),), daemon=True,
                     name="store-retry").start()
    runner.storeindex.start_refresh(force=True)
    # The household's Bluetooth (ADR 0038): pairing toasts go to the TV, the
    # one screen a remote or pad on the host drives.
    bluetooth = Bluetooth(notify=lambda text: screens.notify(
        "tv", {"op": "toast", "text": text, "seconds": 4}),
        auto=env.get("BLUETOOTH_AUTOPAIR", "1") != "0")
    # The TV home's "controller" field reads it; built after Screens because its
    # toasts go through it.
    screens.bluetooth = bluetooth
    threading.Thread(target=bluetooth.forever, args=(threading.Event(),), daemon=True,
                     name="bluetooth").start()
    port = int(env.get("RUNNER_PORT", "8980"))
    log(f"api: listening on 0.0.0.0:{port}")
    make_api(runner, "0.0.0.0", port, screens, bluetooth).serve_forever()


if __name__ == "__main__":
    main()
