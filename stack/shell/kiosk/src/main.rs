/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at https://mozilla.org/MPL/2.0/. */

//! Couchdogs kiosk: a minimal Servo embedder for the TV home screen.
//! Based on Servo's `winit_minimal.rs` example; the gamepad bridge follows servoshell's
//! `desktop/gamepad.rs` (both MPL-2.0, https://github.com/servo/servo).
//! One webview, full screen, no toolbar. Gamepads go to the page through the Gamepad API.
//! Exits non-zero when the page crashes so the caller can restart it.

use std::cell::RefCell;
use std::error::Error;
use std::net::{SocketAddr, TcpStream};
use std::rc::Rc;
use std::time::Duration;

use euclid::Scale;
use gilrs::{EventType, Gilrs};
use log::warn;
use servo::{
    EventLoopWaker, GamepadEvent, GamepadIndex, GamepadInputBounds, GamepadSupportedHapticEffects,
    GamepadUpdateType, InputEvent, LoadStatus, Preferences, RenderingContext, Servo, ServoBuilder,
    WebView, WebViewBuilder, WindowRenderingContext,
};
use url::Url;
use winit::application::ApplicationHandler;
use winit::event::WindowEvent;
use winit::event_loop::{ActiveEventLoop, EventLoop, EventLoopProxy};
use winit::raw_window_handle::{HasDisplayHandle, HasWindowHandle};
use winit::window::{Fullscreen, Window};

const DEFAULT_URL: &str = "http://127.0.0.1:8970/";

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
    fn notify_load_status_changed(&self, _: WebView, status: LoadStatus) {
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
                    forward_gamepad(event, name, webview);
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
            // Keyboard and mouse are deliberately not forwarded: the TV is driven by gamepads.
            _ => {},
        }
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

fn forward_gamepad(event: gilrs::Event, name: String, webview: &WebView) {
    let index = GamepadIndex(usize::from(event.id));
    let update = |u| Some(GamepadEvent::Updated(index, u));
    let gamepad_event = match event.event {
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
                _ => return,
            };
            update(GamepadUpdateType::Axis(i, v as f64))
        },
        EventType::Connected => Some(GamepadEvent::Connected(
            index,
            name,
            GamepadInputBounds { axis_bounds: (-1.0, 1.0), button_bounds: (0.0, 1.0) },
            GamepadSupportedHapticEffects { supports_dual_rumble: false, supports_trigger_rumble: false },
        )),
        EventType::Disconnected => Some(GamepadEvent::Disconnected(index)),
        _ => None,
    };
    if let Some(e) = gamepad_event {
        webview.notify_input_event(InputEvent::Gamepad(e));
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
