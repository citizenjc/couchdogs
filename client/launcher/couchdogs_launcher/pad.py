"""The pad reader: SDL game controllers, polled on a timer, to actions.

Maps a pad to the same actions as arrows / Enter / Esc, so a handheld with
only a controller can drive the whole window (spec: usable with a pad, a
keyboard or a mouse). app.py owns the timer and translates the actions into
Qt key events, so navigation is one code path for all three inputs.

No Qt here: SDL only, and only this module imports it.
"""

import ctypes
import time

from sdl2 import (
    SDL_CONTROLLERAXISMOTION,
    SDL_CONTROLLERBUTTONDOWN,
    SDL_CONTROLLERBUTTONUP,
    SDL_CONTROLLERDEVICEREMOVED,
    SDL_CONTROLLER_BUTTON_A,
    SDL_CONTROLLER_BUTTON_B,
    SDL_CONTROLLER_BUTTON_DPAD_DOWN,
    SDL_CONTROLLER_BUTTON_DPAD_LEFT,
    SDL_CONTROLLER_BUTTON_DPAD_RIGHT,
    SDL_CONTROLLER_BUTTON_DPAD_UP,
    SDL_CONTROLLER_AXIS_LEFTX,
    SDL_CONTROLLER_AXIS_LEFTY,
    SDL_CONTROLLERDEVICEADDED,
    SDL_Event,
    SDL_GameControllerClose,
    SDL_GameControllerGetJoystick,
    SDL_GameControllerOpen,
    SDL_INIT_GAMECONTROLLER,
    SDL_Init,
    SDL_IsGameController,
    SDL_JoystickInstanceID,
    SDL_PollEvent,
    SDL_QuitSubSystem,
)

_BUTTONS = {
    SDL_CONTROLLER_BUTTON_DPAD_UP: "up",
    SDL_CONTROLLER_BUTTON_DPAD_DOWN: "down",
    SDL_CONTROLLER_BUTTON_DPAD_LEFT: "left",
    SDL_CONTROLLER_BUTTON_DPAD_RIGHT: "right",
    SDL_CONTROLLER_BUTTON_A: "accept",
    SDL_CONTROLLER_BUTTON_B: "back",
}


class Pad:
    """Polls SDL and calls ``callback(action)`` for up / down / left /
    right / accept / back. Held directions repeat, so a list can be scrolled
    without re-pressing. Controllers that connect or disconnect mid-run are
    picked up (hotplug) from SDL's device events."""

    def __init__(self, callback, repeat_delay: float = 0.45, repeat_rate: float = 0.12, deadzone: int = 12000):
        self._callback = callback
        self._repeat_delay = repeat_delay
        self._repeat_rate = repeat_rate
        self._deadzone = deadzone
        # SDL_GameController handles by joystick instance id.
        self._controllers: dict[int, ctypes.c_void_p] = {}
        # (instance id, action) -> (held since, last emitted), for repeats.
        self._held: dict[tuple[int, str], tuple[float, float]] = {}
        # (instance id, axis) -> "left"/"right"/"up"/"down"/None, so a stick
        # crossing the deadzone is an edge, not a stream of repeats.
        self._axes: dict[tuple[int, int], str | None] = {}
        if SDL_Init(SDL_INIT_GAMECONTROLLER) != 0:
            from sdl2 import SDL_GetError

            raise RuntimeError(f"SDL could not start: {SDL_GetError().decode('utf-8', 'replace')}")

    def poll(self) -> None:
        event = SDL_Event()
        while SDL_PollEvent(ctypes.byref(event)):
            kind = event.type
            if kind == SDL_CONTROLLERDEVICEADDED:
                self._open(event.cdevice.which)
            elif kind == SDL_CONTROLLERDEVICEREMOVED:
                self._close(event.cdevice.which)
            elif kind == SDL_CONTROLLERBUTTONDOWN:
                self._press(event.cbutton.which, _BUTTONS.get(event.cbutton.button))
            elif kind == SDL_CONTROLLERBUTTONUP:
                self._release(event.cbutton.which, _BUTTONS.get(event.cbutton.button))
            elif kind == SDL_CONTROLLERAXISMOTION:
                self._axis(event.caxis.which, event.caxis.axis, event.caxis.value)
        self._repeat()

    def close(self) -> None:
        for controller in self._controllers.values():
            SDL_GameControllerClose(controller)
        self._controllers.clear()
        self._held.clear()
        self._axes.clear()
        SDL_QuitSubSystem(SDL_INIT_GAMECONTROLLER)

    def _open(self, device: int) -> None:
        if not SDL_IsGameController(device):
            return
        controller = SDL_GameControllerOpen(device)
        if not controller:
            return
        instance = SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(controller))
        self._controllers[instance] = controller

    def _close(self, instance: int) -> None:
        controller = self._controllers.pop(instance, None)
        if controller:
            SDL_GameControllerClose(controller)
        for key in [k for k in self._held if k[0] == instance]:
            del self._held[key]
        for key in [k for k in self._axes if k[0] == instance]:
            del self._axes[key]

    def _press(self, instance: int, action: str | None) -> None:
        if action is None:
            return
        key = (instance, action)
        if key in self._held:
            return
        now = time.monotonic()
        self._held[key] = (now, now)
        self._callback(action)

    def _release(self, instance: int, action: str | None) -> None:
        if action is None:
            return
        self._held.pop((instance, action), None)

    def _axis(self, instance: int, axis: int, value: int) -> None:
        if axis not in (SDL_CONTROLLER_AXIS_LEFTX, SDL_CONTROLLER_AXIS_LEFTY):
            return
        horizontal = axis == SDL_CONTROLLER_AXIS_LEFTX
        if abs(value) < self._deadzone:
            direction = None
        elif horizontal:
            direction = "right" if value > 0 else "left"
        else:
            direction = "down" if value > 0 else "up"
        key = (instance, axis)
        if self._axes.get(key) == direction:
            return
        previous = self._axes.get(key)
        if previous is not None:
            self._release(instance, previous)
        self._axes[key] = direction
        if direction is not None:
            self._press(instance, direction)

    def _repeat(self) -> None:
        now = time.monotonic()
        for key, (since, last) in list(self._held.items()):
            if now - since >= self._repeat_delay and now - last >= self._repeat_rate:
                self._held[key] = (since, now)
                self._callback(key[1])
