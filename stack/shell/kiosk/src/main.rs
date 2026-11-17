/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at https://mozilla.org/MPL/2.0/. */

//! Couchdogs kiosk: a minimal Servo embedder for the TV home screen.
//! Based on Servo's `winit_minimal.rs` example; the gamepad bridge follows servoshell's
//! `desktop/gamepad.rs` and the mouse and key conversions its `desktop/headed_window.rs`
//! and `desktop/keyutils.rs` (all MPL-2.0, https://github.com/servo/servo).
//! One webview, full screen, no toolbar. Gamepads go to the page through the Gamepad API;
//! mouse, wheel and keys go through Servo's input events, so a Moonlight device's tap is a
//! click on a tile and its on-screen keyboard reaches a search field (ADR 0028).
//! Exits non-zero when the page crashes so the caller can restart it.

use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::error::Error;
use std::net::{SocketAddr, TcpStream};
use std::rc::Rc;
use std::time::Duration;

use euclid::Scale;
use gilrs::{EventType, Gilrs};
use log::warn;
use servo::{
    Code, DevicePoint, EventLoopWaker, GamepadEvent, GamepadIndex, GamepadInputBounds,
    GamepadSupportedHapticEffects, GamepadUpdateType, InputEvent, Key, KeyState, KeyboardEvent,
    LoadStatus, Location, Modifiers, MouseButton as ServoMouseButton, MouseButtonAction,
    MouseButtonEvent, MouseMoveEvent, NamedKey, Preferences, RenderingContext, Servo, ServoBuilder,
    WebView, WebViewBuilder, WheelDelta, WheelEvent, WheelMode, WindowRenderingContext,
};
use url::Url;
use winit::application::ApplicationHandler;
use winit::event::{ElementState, MouseButton, MouseScrollDelta, WindowEvent};
use winit::event_loop::{ActiveEventLoop, EventLoop, EventLoopProxy};
use winit::keyboard::{
    Key as WinitKey, KeyCode, KeyLocation as WinitKeyLocation, ModifiersState,
    NamedKey as WinitNamedKey, PhysicalKey,
};
use winit::raw_window_handle::{HasDisplayHandle, HasWindowHandle};
use winit::window::{Fullscreen, Window};

const DEFAULT_URL: &str = "http://127.0.0.1:8970/";
/// One wheel line as pixels: servoshell's value, which is what a notched wheel on a
/// desktop scrolling a page is tuned for.
const LINE_HEIGHT: f32 = 76.0;
const LINE_WIDTH: f32 = 76.0;

enum AppEvent {
    Wake,
    Gamepad(gilrs::Event, String),
    Reload,
}

fn main() -> Result<(), Box<dyn Error>> {
    rustls::crypto::aws_lc_rs::default_provider()
        .install_default()
        .expect("Failed to install crypto provider");
    let url = std::env::args().nth(1).unwrap_or_else(|| DEFAULT_URL.into());
    let url = Url::parse(&url)?;
    let backend = url.socket_addrs(|| None)?.into_iter().next().ok_or("URL has no address")?;
    // Load only once the backend answers: a first load against a closed port leaves
    // Servo's error page, which has no gamepad navigation.
    let mut waited = 0;
    while !backend_up(backend) {
        if waited % 50 == 0 {
            eprintln!("couchdogs-kiosk: waiting for {backend}");
        }
        waited += 1;
        std::thread::sleep(Duration::from_millis(200));
    }

    let event_loop = EventLoop::<AppEvent>::with_user_event().build()?;
    let proxy = event_loop.create_proxy();
    spawn_gamepad_thread(proxy.clone());
    let mut app = App { url, backend, proxy, state: None };
    Ok(event_loop.run_app(&mut app)?)
}

struct AppState {
    window: Window,
    servo: Servo,
    rendering_context: Rc<WindowRenderingContext>,
    webview: RefCell<Option<WebView>>,
    backend: SocketAddr,
    proxy: EventLoopProxy<AppEvent>,
    /// The pointer's last position, in device pixels as Servo wants it: a click and
    /// a wheel event carry no position of their own, and the hit test needs one.
    mouse: Cell<Option<DevicePoint>>,
    modifiers: Cell<ModifiersState>,
    pads: RefCell<PadSlots>,
}

/// Which page slot (`navigator.getGamepads()` index) each gilrs pad has. Servo 0.8 puts a
/// connected pad in the page's first free slot and ignores the index we give, but it takes
/// our index as the slot for every update and disconnect. gilrs ids are not slots: gilrs
/// gives a returning pad of the same kind its old id, and padd's pads all look alike. So
/// once pads had come and gone, a press or its release went to another slot, and one press
/// ran across a whole row as a held button. We keep Servo's choice here and send slots.
struct PadSlots {
    /// Servo's list: it never gets shorter (its shrink step checks the wrong thing), and a
    /// shorter one would pick the same slots anyway.
    slots: Vec<Option<usize>>,
    /// Connected pads by gilrs id, with the name a new page is told.
    names: BTreeMap<usize, String>,
    /// A page is loading: a pad announced now could reach the old page, so the loaded one
    /// is told about it instead.
    loading: bool,
}

impl PadSlots {
    fn new() -> Self {
        PadSlots { slots: Vec::new(), names: BTreeMap::new(), loading: true }
    }

    /// The slot Servo will give this pad, or None if the page already has it.
    fn connect(&mut self, id: usize, name: String) -> Option<usize> {
        self.names.insert(id, name);
        if self.loading || self.slot(id).is_some() {
            return None;
        }
        let slot = match self.slots.iter().position(Option::is_none) {
            Some(free) => free,
            None => {
                self.slots.push(None);
                self.slots.len() - 1
            },
        };
        self.slots[slot] = Some(id);
        Some(slot)
    }

    fn disconnect(&mut self, id: usize) -> Option<usize> {
        self.names.remove(&id);
        let slot = self.slot(id)?;
        self.slots[slot] = None;
        Some(slot)
    }

    fn slot(&self, id: usize) -> Option<usize> {
        self.slots.iter().position(|s| *s == Some(id))
    }
}

impl AppState {
    /// One input event for the page. The page's own handlers (tiles, cards, the
    /// keydown map) do the rest, so a Moonlight device's tap works on the home
    /// screen the way it works in an app.
    fn send_input(&self, event: InputEvent) {
        let posted = match self.webview.borrow().as_ref() {
            Some(webview) => {
                webview.notify_input_event(event);
                true
            },
            None => false,
        };
        if posted {
            // Servo queues an input event; spinning here is what makes it reach the page
            // before the next repaint, as servoshell does.
            self.servo.spin_event_loop();
        }
    }
}

impl servo::WebViewDelegate for AppState {
    fn notify_new_frame_ready(&self, _: WebView) {
        self.window.request_redraw();
    }
    fn notify_crashed(&self, _: WebView, reason: String, _: Option<String>) {
        // Let the start script restart us with a clean engine instead of showing a dead page.
        eprintln!("couchdogs-kiosk: page crashed: {reason}");
        std::process::exit(2);
    }
    fn notify_load_status_changed(&self, webview: WebView, status: LoadStatus) {
        // A new page starts with no pads (Servo does not carry them across documents), so
        // forget the slots when a load starts and tell the loaded page about every pad.
        match status {
            LoadStatus::Started => {
                let mut pads = self.pads.borrow_mut();
                pads.slots.clear();
                pads.loading = true;
            },
            LoadStatus::Complete | LoadStatus::Stopped => {
                let mut pads = self.pads.borrow_mut();
                pads.loading = false;
                let names: Vec<_> = pads.names.iter().map(|(id, n)| (*id, n.clone())).collect();
                for (id, name) in names {
                    if let Some(slot) = pads.connect(id, name.clone()) {
                        webview.notify_input_event(InputEvent::Gamepad(connected(slot, name)));
                    }
                }
            },
            _ => {},
        }
        // The backend can go away later (its container restarting): a load that finished
        // while it was down is Servo's error page (same URL, so the URL cannot tell).
        // Retry until the backend answers again.
        if matches!(status, LoadStatus::Complete) && !backend_up(self.backend) {
            eprintln!("couchdogs-kiosk: backend down after load, retrying");
            let proxy = self.proxy.clone();
            std::thread::spawn(move || {
                std::thread::sleep(Duration::from_secs(2));
                let _ = proxy.send_event(AppEvent::Reload);
            });
        }
    }
}

struct App {
    url: Url,
    backend: SocketAddr,
    proxy: EventLoopProxy<AppEvent>,
    state: Option<Rc<AppState>>,
}

impl ApplicationHandler<AppEvent> for App {
    fn resumed(&mut self, event_loop: &ActiveEventLoop) {
        if self.state.is_some() {
            return;
        }
        let display_handle = event_loop.display_handle().expect("display handle");
        let attrs = Window::default_attributes()
            .with_title("Couchdogs")
            .with_decorations(false)
            .with_fullscreen(Some(Fullscreen::Borderless(None)));
        let window = event_loop.create_window(attrs).expect("create window");
        window.set_cursor_visible(false);
        let window_handle = window.window_handle().expect("window handle");
        let rendering_context = Rc::new(
            WindowRenderingContext::new(display_handle, window_handle, window.inner_size())
                .expect("rendering context"),
        );
        let _ = rendering_context.make_current();

        let preferences = Preferences {
            dom_gamepad_enabled: true,
            ..Default::default()
        };
        let servo = ServoBuilder::default()
            .preferences(preferences)
            .event_loop_waker(Box::new(Waker(self.proxy.clone())))
            .build();
        servo.setup_logging();

        let state = Rc::new(AppState {
            window,
            servo,
            rendering_context,
            webview: RefCell::new(None),
            backend: self.backend,
            proxy: self.proxy.clone(),
            mouse: Cell::new(None),
            modifiers: Cell::new(ModifiersState::empty()),
            pads: RefCell::new(PadSlots::new()),
        });
        let webview = WebViewBuilder::new(&state.servo, state.rendering_context.clone())
            .url(self.url.clone())
            .hidpi_scale_factor(Scale::new(state.window.scale_factor() as f32))
            .delegate(state.clone())
            .build();
        webview.show();
        webview.set_focused(true);
        *state.webview.borrow_mut() = Some(webview);
        self.state = Some(state);
    }

    fn user_event(&mut self, _: &ActiveEventLoop, event: AppEvent) {
        let Some(state) = &self.state else { return };
        match event {
            AppEvent::Wake => {},
            AppEvent::Gamepad(event, name) => {
                if let Some(webview) = state.webview.borrow().as_ref() {
                    forward_gamepad(event, name, webview, &mut state.pads.borrow_mut());
                }
            },
            AppEvent::Reload => {
                if let Some(webview) = state.webview.borrow().as_ref() {
                    webview.load(self.url.clone());
                }
            },
        }
        state.servo.spin_event_loop();
    }

    fn window_event(&mut self, event_loop: &ActiveEventLoop, _: winit::window::WindowId, event: WindowEvent) {
        let Some(state) = &self.state else { return };
        state.servo.spin_event_loop();
        // Mouse and keys first: the page's own handlers answer them, and an app in
        // front never sees this window's events at all (ADR 0028).
        if let Some(input) = input_event(state, &event) {
            state.send_input(input);
        }
        match event {
            WindowEvent::CloseRequested => event_loop.exit(),
            WindowEvent::RedrawRequested => {
                if let Some(webview) = state.webview.borrow().as_ref() {
                    webview.paint();
                    state.rendering_context.present();
                }
            },
            WindowEvent::Resized(size) => {
                if let Some(webview) = state.webview.borrow().as_ref() {
                    webview.resize(size);
                }
            },
            // Everything else is the window's business, or handled above.
            _ => {},
        }
    }
}

/// The Servo input event for a window event, if it is one: pointer moves, clicks,
/// the wheel and keys. The pointer's position is kept here because a click and a
/// wheel event do not carry one.
fn input_event(app: &AppState, event: &WindowEvent) -> Option<InputEvent> {
    match event {
        WindowEvent::CursorMoved { position, .. } => {
            let point = DevicePoint::new(position.x as f32, position.y as f32);
            app.mouse.set(Some(point));
            Some(InputEvent::MouseMove(MouseMoveEvent::new(point.into())))
        },
        // `state` here is the button's, not the app's: the window event's own field
        // is called state too.
        WindowEvent::MouseInput { state, button, .. } => {
            let action = match state {
                ElementState::Pressed => MouseButtonAction::Down,
                ElementState::Released => MouseButtonAction::Up,
            };
            let button = map_mouse_button(button);
            let point = app.mouse.get().unwrap_or_else(|| DevicePoint::new(0.0, 0.0));
            Some(InputEvent::MouseButton(MouseButtonEvent::new(action, button, point.into())))
        },
        WindowEvent::MouseWheel { delta, .. } => {
            let (x, y) = match delta {
                MouseScrollDelta::LineDelta(x, y) => {
                    ((x * LINE_WIDTH) as f64, (y * LINE_HEIGHT) as f64)
                },
                MouseScrollDelta::PixelDelta(position) => (position.x, position.y),
            };
            let point = app.mouse.get().unwrap_or_else(|| DevicePoint::new(0.0, 0.0));
            Some(InputEvent::Wheel(WheelEvent::new(
                WheelDelta {
                    x,
                    y,
                    z: 0.0,
                    mode: WheelMode::DeltaPixel,
                },
                point.into(),
            )))
        },
        WindowEvent::ModifiersChanged(modifiers) => {
            app.modifiers.set(modifiers.state());
            None
        },
        WindowEvent::KeyboardInput { event, .. } => {
            let keyboard = KeyboardEvent::new_without_event(
                match event.state {
                    ElementState::Pressed => KeyState::Down,
                    ElementState::Released => KeyState::Up,
                },
                map_key(&event.logical_key),
                map_code(&event.physical_key),
                map_location(event.location),
                servo_modifiers(app.modifiers.get()),
                event.repeat,
                false,
            );
            Some(InputEvent::Keyboard(keyboard))
        },
        _ => None,
    }
}

/// The page's keydown map reads `event.key` (arrows, Enter, Escape, Backspace,
/// ContextMenu, letters), so the logical key has to survive the conversion.
fn map_key(key: &WinitKey) -> Key {
    match key {
        WinitKey::Character(text) => Key::Character(text.to_string()),
        WinitKey::Named(named) => match named {
            WinitNamedKey::ArrowLeft => Key::Named(NamedKey::ArrowLeft),
            WinitNamedKey::ArrowRight => Key::Named(NamedKey::ArrowRight),
            WinitNamedKey::ArrowUp => Key::Named(NamedKey::ArrowUp),
            WinitNamedKey::ArrowDown => Key::Named(NamedKey::ArrowDown),
            WinitNamedKey::Enter => Key::Named(NamedKey::Enter),
            WinitNamedKey::Escape => Key::Named(NamedKey::Escape),
            WinitNamedKey::Backspace => Key::Named(NamedKey::Backspace),
            WinitNamedKey::Tab => Key::Named(NamedKey::Tab),
            WinitNamedKey::Delete => Key::Named(NamedKey::Delete),
            WinitNamedKey::Home => Key::Named(NamedKey::Home),
            WinitNamedKey::End => Key::Named(NamedKey::End),
            WinitNamedKey::PageUp => Key::Named(NamedKey::PageUp),
            WinitNamedKey::PageDown => Key::Named(NamedKey::PageDown),
            WinitNamedKey::ContextMenu => Key::Named(NamedKey::ContextMenu),
            WinitNamedKey::Shift => Key::Named(NamedKey::Shift),
            WinitNamedKey::Control => Key::Named(NamedKey::Control),
            WinitNamedKey::Alt => Key::Named(NamedKey::Alt),
            WinitNamedKey::Super => Key::Named(NamedKey::Meta),
            // A search field wants a space, not a named key (keyboard_types has no
            // NamedKey::Space): this is servoshell's own mapping.
            WinitNamedKey::Space => Key::Character(" ".to_string()),
            _ => Key::Named(NamedKey::Unidentified),
        },
        WinitKey::Unidentified(_) | WinitKey::Dead(_) => Key::Named(NamedKey::Unidentified),
    }
}

/// The physical key (`event.code`), for the pages that use it. Unidentified is a
/// valid answer and costs nothing: nothing in the shell reads `code`.
fn map_code(physical: &PhysicalKey) -> Code {
    let PhysicalKey::Code(code) = physical else {
        return Code::Unidentified;
    };
    match code {
        KeyCode::KeyA => Code::KeyA,
        KeyCode::KeyB => Code::KeyB,
        KeyCode::KeyC => Code::KeyC,
        KeyCode::KeyD => Code::KeyD,
        KeyCode::KeyE => Code::KeyE,
        KeyCode::KeyF => Code::KeyF,
        KeyCode::KeyG => Code::KeyG,
        KeyCode::KeyH => Code::KeyH,
        KeyCode::KeyI => Code::KeyI,
        KeyCode::KeyJ => Code::KeyJ,
        KeyCode::KeyK => Code::KeyK,
        KeyCode::KeyL => Code::KeyL,
        KeyCode::KeyM => Code::KeyM,
        KeyCode::KeyN => Code::KeyN,
        KeyCode::KeyO => Code::KeyO,
        KeyCode::KeyP => Code::KeyP,
        KeyCode::KeyQ => Code::KeyQ,
        KeyCode::KeyR => Code::KeyR,
        KeyCode::KeyS => Code::KeyS,
        KeyCode::KeyT => Code::KeyT,
        KeyCode::KeyU => Code::KeyU,
        KeyCode::KeyV => Code::KeyV,
        KeyCode::KeyW => Code::KeyW,
        KeyCode::KeyX => Code::KeyX,
        KeyCode::KeyY => Code::KeyY,
        KeyCode::KeyZ => Code::KeyZ,
        KeyCode::Digit0 => Code::Digit0,
        KeyCode::Digit1 => Code::Digit1,
        KeyCode::Digit2 => Code::Digit2,
        KeyCode::Digit3 => Code::Digit3,
        KeyCode::Digit4 => Code::Digit4,
        KeyCode::Digit5 => Code::Digit5,
        KeyCode::Digit6 => Code::Digit6,
        KeyCode::Digit7 => Code::Digit7,
        KeyCode::Digit8 => Code::Digit8,
        KeyCode::Digit9 => Code::Digit9,
        KeyCode::ArrowLeft => Code::ArrowLeft,
        KeyCode::ArrowRight => Code::ArrowRight,
        KeyCode::ArrowUp => Code::ArrowUp,
        KeyCode::ArrowDown => Code::ArrowDown,
        KeyCode::Enter => Code::Enter,
        KeyCode::Escape => Code::Escape,
        KeyCode::Backspace => Code::Backspace,
        KeyCode::Tab => Code::Tab,
        KeyCode::Space => Code::Space,
        KeyCode::Delete => Code::Delete,
        KeyCode::Home => Code::Home,
        KeyCode::End => Code::End,
        KeyCode::PageUp => Code::PageUp,
        KeyCode::PageDown => Code::PageDown,
        KeyCode::ContextMenu => Code::ContextMenu,
        KeyCode::ShiftLeft => Code::ShiftLeft,
        KeyCode::ShiftRight => Code::ShiftRight,
        KeyCode::ControlLeft => Code::ControlLeft,
        KeyCode::ControlRight => Code::ControlRight,
        KeyCode::AltLeft => Code::AltLeft,
        KeyCode::AltRight => Code::AltRight,
        KeyCode::SuperLeft => Code::MetaLeft,
        KeyCode::SuperRight => Code::MetaRight,
        _ => Code::Unidentified,
    }
}

fn map_location(location: WinitKeyLocation) -> Location {
    match location {
        WinitKeyLocation::Standard => Location::Standard,
        WinitKeyLocation::Left => Location::Left,
        WinitKeyLocation::Right => Location::Right,
        WinitKeyLocation::Numpad => Location::Numpad,
    }
}

fn servo_modifiers(state: ModifiersState) -> Modifiers {
    let mut modifiers = Modifiers::empty();
    modifiers.set(Modifiers::CONTROL, state.control_key());
    modifiers.set(Modifiers::SHIFT, state.shift_key());
    modifiers.set(Modifiers::ALT, state.alt_key());
    modifiers.set(Modifiers::META, state.super_key());
    modifiers
}

/// winit's mouse buttons as Servo's: a tap arrives as the left one, and a
/// device's right click and middle click are the other two.
fn map_mouse_button(button: &MouseButton) -> ServoMouseButton {
    match button {
        MouseButton::Left => ServoMouseButton::Primary,
        MouseButton::Right => ServoMouseButton::Secondary,
        MouseButton::Middle => ServoMouseButton::Auxiliary,
        MouseButton::Back => ServoMouseButton::Back,
        MouseButton::Forward => ServoMouseButton::Forward,
        MouseButton::Other(value) => ServoMouseButton::Other(*value),
    }
}

struct Waker(EventLoopProxy<AppEvent>);

impl EventLoopWaker for Waker {
    fn clone_box(&self) -> Box<dyn EventLoopWaker> {
        Box::new(Waker(self.0.clone()))
    }
    fn wake(&self) {
        let _ = self.0.send_event(AppEvent::Wake);
    }
}

/// gilrs runs on its own thread and hands events to the winit loop, where the webview lives.
fn spawn_gamepad_thread(proxy: EventLoopProxy<AppEvent>) {
    std::thread::Builder::new()
        .name("GamepadThread".into())
        .spawn(move || {
            let mut gilrs = match Gilrs::new() {
                Ok(g) => g,
                Err(e) => return warn!("no gamepad input: {e}"),
            };
            // Pads present at start produce no Connected event, and one sent now would arrive
            // before the webview exists and be dropped. As servoshell does: announce such a pad
            // just before its first event.
            let mut unannounced: Vec<_> = gilrs.gamepads().map(|(id, _)| id).collect();
            eprintln!("couchdogs-kiosk: {} gamepad(s) at start", unannounced.len());
            loop {
                while let Some(event) = gilrs.next_event_blocking(Some(Duration::from_millis(100))) {
                    if let Some(i) = unannounced.iter().position(|&id| id == event.id) {
                        unannounced.swap_remove(i);
                        gilrs.insert_event(gilrs::Event::new(event.id, EventType::Connected));
                        gilrs.insert_event(event);
                        continue;
                    }
                    let name = gilrs.gamepad(event.id).name().to_owned();
                    if matches!(event.event, EventType::Connected) {
                        eprintln!("couchdogs-kiosk: gamepad connected: {name}");
                    }
                    if proxy.send_event(AppEvent::Gamepad(event, name)).is_err() {
                        return;
                    }
                }
            }
        })
        .expect("spawn gamepad thread");
}

fn forward_gamepad(event: gilrs::Event, name: String, webview: &WebView, pads: &mut PadSlots) {
    let id = usize::from(event.id);
    let gamepad_event = match event.event {
        EventType::Connected => pads.connect(id, name).map(|slot| connected(slot, gilrs_name(&*pads, id))),
        EventType::Disconnected => pads.disconnect(id).map(|slot| GamepadEvent::Disconnected(GamepadIndex(slot))),
        // A pad the page does not have (yet): nothing to update.
        _ => match pads.slot(id) {
            Some(slot) => pad_update(event.event, GamepadIndex(slot)),
            None => None,
        },
    };
    if let Some(e) = gamepad_event {
        webview.notify_input_event(InputEvent::Gamepad(e));
    }
}

fn gilrs_name(pads: &PadSlots, id: usize) -> String {
    pads.names.get(&id).cloned().unwrap_or_default()
}

fn connected(slot: usize, name: String) -> GamepadEvent {
    GamepadEvent::Connected(
        GamepadIndex(slot),
        name,
        GamepadInputBounds { axis_bounds: (-1.0, 1.0), button_bounds: (0.0, 1.0) },
        GamepadSupportedHapticEffects { supports_dual_rumble: false, supports_trigger_rumble: false },
    )
}

fn pad_update(event: EventType, index: GamepadIndex) -> Option<GamepadEvent> {
    let update = |u| Some(GamepadEvent::Updated(index, u));
    match event {
        EventType::ButtonPressed(b, _) => match map_button(b) {
            Some(i) if !matches!(i, 6 | 7) => update(GamepadUpdateType::Button(i, 1.0)),
            _ => None,
        },
        EventType::ButtonReleased(b, _) => match map_button(b) {
            Some(i) if !matches!(i, 6 | 7) => update(GamepadUpdateType::Button(i, 0.0)),
            _ => None,
        },
        // Triggers are analog: their value comes through ButtonChanged.
        EventType::ButtonChanged(b, v, _) => match map_button(b) {
            Some(i @ (6 | 7)) => update(GamepadUpdateType::Button(i, v as f64)),
            _ => None,
        },
        EventType::AxisChanged(axis, v, _) => {
            // The Gamepad spec has down positive; gilrs has up positive.
            let (i, v) = match axis {
                gilrs::Axis::LeftStickX => (0, v),
                gilrs::Axis::LeftStickY => (1, -v),
                gilrs::Axis::RightStickX => (2, v),
                gilrs::Axis::RightStickY => (3, -v),
                _ => return None,
            };
            update(GamepadUpdateType::Axis(i, v as f64))
        },
        _ => None,
    }
}

/// Standard Gamepad button index: https://www.w3.org/TR/gamepad/#dfn-represents-a-standard-gamepad-button
fn map_button(button: gilrs::Button) -> Option<usize> {
    use gilrs::Button::*;
    Some(match button {
        South => 0,
        East => 1,
        West => 2,
        North => 3,
        LeftTrigger => 4,
        RightTrigger => 5,
        LeftTrigger2 => 6,
        RightTrigger2 => 7,
        Select => 8,
        Start => 9,
        LeftThumb => 10,
        RightThumb => 11,
        DPadUp => 12,
        DPadDown => 13,
        DPadLeft => 14,
        DPadRight => 15,
        Mode => 16,
        _ => return None,
    })
}

fn backend_up(addr: SocketAddr) -> bool {
    TcpStream::connect_timeout(&addr, Duration::from_millis(500)).is_ok()
}
