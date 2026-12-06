//! The desktop shell around the web UI: tray menu and icon, the mini orb window,
//! show/hide, and closing to the tray. Anything that talks to Santro Core (push-to-talk,
//! mute, brief, kill) is done by the web UI, which holds the token and the API client; the
//! tray only asks it to, with a `tray-action` event.

use tauri::{
    image::Image,
    menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, Runtime, WebviewWindow, WindowEvent,
};

pub const MAIN: &str = "main";
pub const MINI: &str = "mini";
const TRAY: &str = "santro";
const ICON_SIZE: u32 = 32;

/// Tray states the web UI reports (contract `VoiceState`, folded into what the icon shows).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TrayState {
    Idle,
    Listening,
    Thinking,
    Speaking,
    Muted,
    Off,
}

impl TrayState {
    pub fn parse(value: &str) -> Self {
        match value {
            "idle" => Self::Idle,
            "listening" => Self::Listening,
            "thinking" => Self::Thinking,
            "speaking" => Self::Speaking,
            "muted" => Self::Muted,
            _ => Self::Off,
        }
    }

    /// RGB of the orb in the tray.
    pub fn color(self) -> [u8; 3] {
        match self {
            Self::Idle => [0x64, 0xe2, 0xf1],      // accent cyan
            Self::Listening => [0x4a, 0xde, 0x80], // green
            Self::Thinking => [0xa7, 0x8b, 0xfa],  // violet
            Self::Speaking => [0x60, 0xa5, 0xfa],  // blue
            Self::Muted => [0xf8, 0x71, 0x71],     // red
            Self::Off => [0x6b, 0x72, 0x80],       // grey
        }
    }

    pub fn tooltip(self) -> &'static str {
        match self {
            Self::Idle => "Santro: ready",
            Self::Listening => "Santro: listening",
            Self::Thinking => "Santro: thinking",
            Self::Speaking => "Santro: speaking",
            Self::Muted => "Santro: muted",
            Self::Off => "Santro: voice off",
        }
    }
}

/// A filled, anti-aliased circle (RGBA, `size`×`size`), drawn so no icon files are needed.
pub fn orb_rgba(color: [u8; 3], size: u32) -> Vec<u8> {
    let mut pixels = Vec::with_capacity((size * size * 4) as usize);
    let center = (size as f32 - 1.0) / 2.0;
    let radius = size as f32 / 2.0 - 1.0;
    for y in 0..size {
        for x in 0..size {
            let distance = ((x as f32 - center).powi(2) + (y as f32 - center).powi(2)).sqrt();
            let coverage = (radius - distance + 0.5).clamp(0.0, 1.0);
            pixels.extend_from_slice(&[color[0], color[1], color[2], (coverage * 255.0) as u8]);
        }
    }
    pixels
}

fn icon(state: TrayState) -> Image<'static> {
    Image::new_owned(orb_rgba(state.color(), ICON_SIZE), ICON_SIZE, ICON_SIZE)
}

fn window<R: Runtime>(app: &AppHandle<R>, label: &str) -> Option<WebviewWindow<R>> {
    app.get_webview_window(label)
}

pub fn show_main<R: Runtime>(app: &AppHandle<R>) {
    if let Some(main) = window(app, MAIN) {
        let _ = main.unminimize();
        let _ = main.show();
        let _ = main.set_focus();
    }
}

pub fn toggle<R: Runtime>(app: &AppHandle<R>, label: &str) {
    if let Some(target) = window(app, label) {
        let visible = target.is_visible().unwrap_or(false);
        let focused = target.is_focused().unwrap_or(false);
        if visible && (focused || label == MINI) {
            let _ = target.hide();
        } else {
            let _ = target.unminimize();
            let _ = target.show();
            let _ = target.set_focus();
        }
    }
}

#[tauri::command]
pub fn toggle_main(app: AppHandle) {
    toggle(&app, MAIN);
}

#[tauri::command]
pub fn show_main_window(app: AppHandle) {
    show_main(&app);
}

#[tauri::command]
pub fn toggle_mini(app: AppHandle) {
    toggle(&app, MINI);
}

#[tauri::command]
pub fn set_tray_state(app: AppHandle, state: String) -> Result<(), String> {
    let state = TrayState::parse(&state);
    if let Some(tray) = app.tray_by_id(TRAY) {
        tray.set_icon(Some(icon(state)))
            .map_err(|e| e.to_string())?;
        tray.set_tooltip(Some(state.tooltip()))
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Tray menu entries. Ones the core must act on go to the web UI as `tray-action`.
pub const UI_ACTIONS: [&str; 5] = ["ptt", "mute", "brief", "kill", "next-mode"];

/// The built-in voice modes in the tray's Mode submenu (id, label). Custom modes are in the app.
pub const MODES: [(&str, &str); 4] = [
    ("normal", "Normal"),
    ("monster", "Monster"),
    ("light", "Light"),
    ("work", "Work"),
];

/// The Mode submenu's check items, so `set_tray_mode` can tick the active one.
pub struct TrayModes<R: Runtime>(pub Vec<(String, CheckMenuItem<R>)>);

/// `mode:<id>` for a Mode submenu entry, else None.
pub fn mode_action(id: &str) -> Option<&str> {
    id.strip_prefix("mode:")
        .filter(|mode| MODES.iter().any(|(known, _)| known == mode))
}

#[tauri::command]
pub fn set_tray_mode(app: AppHandle, mode: String) {
    if let Some(items) = app.try_state::<TrayModes<tauri::Wry>>() {
        for (id, item) in &items.0 {
            let _ = item.set_checked(*id == mode);
        }
    }
}

pub fn build_tray<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<()> {
    let items = [
        MenuItem::with_id(app, "show", "Show / Hide Santro", true, None::<&str>)?,
        MenuItem::with_id(
            app,
            "ptt",
            "Push-to-talk (start / stop)",
            true,
            None::<&str>,
        )?,
        MenuItem::with_id(app, "mute", "Mute / Unmute", true, None::<&str>)?,
        MenuItem::with_id(app, "brief", "Run morning brief", true, None::<&str>)?,
        MenuItem::with_id(app, "mini", "Mini orb", true, None::<&str>)?,
        MenuItem::with_id(app, "kill", "Kill: stop everything", true, None::<&str>)?,
    ];
    let mut checks = Vec::new();
    for (id, label) in MODES {
        let item = CheckMenuItem::with_id(
            app,
            format!("mode:{id}"),
            label,
            true,
            id == "normal",
            None::<&str>,
        )?;
        checks.push((id.to_string(), item));
    }
    let next = MenuItem::with_id(app, "next-mode", "Next mode", true, None::<&str>)?;
    let mode_separator = PredefinedMenuItem::separator(app)?;
    let modes = Submenu::with_items(
        app,
        "Mode",
        true,
        &[
            &checks[0].1,
            &checks[1].1,
            &checks[2].1,
            &checks[3].1,
            &mode_separator,
            &next,
        ],
    )?;
    app.manage(TrayModes(checks));
    let separator = PredefinedMenuItem::separator(app)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Santro", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &items[0], &items[1], &items[2], &modes, &items[3], &items[4], &separator, &items[5],
            &separator, &quit,
        ],
    )?;
    TrayIconBuilder::with_id(TRAY)
        .icon(icon(TrayState::Off))
        .tooltip(TrayState::Off.tooltip())
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "show" => toggle(app, MAIN),
            "mini" => toggle(app, MINI),
            "quit" => app.exit(0),
            id if UI_ACTIONS.contains(&id) || mode_action(id).is_some() => {
                let _ = app.emit_to(MAIN, "tray-action", id);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                toggle(tray.app_handle(), MAIN);
            }
        })
        .build(app)?;
    Ok(())
}

/// Closing the main window hides it to the tray; Quit is in the tray menu.
pub fn on_window_event<R: Runtime>(window: &tauri::Window<R>, event: &WindowEvent) {
    if let WindowEvent::CloseRequested { api, .. } = event {
        if window.label() == MAIN || window.label() == MINI {
            api.prevent_close();
            let _ = window.hide();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_known_modes_become_actions() {
        assert_eq!(mode_action("mode:work"), Some("work"));
        assert_eq!(mode_action("mode:pirate"), None);
        assert_eq!(mode_action("kill"), None);
    }

    #[test]
    fn every_voice_state_has_an_icon_and_tooltip() {
        for name in [
            "idle",
            "listening",
            "thinking",
            "speaking",
            "muted",
            "disabled",
            "?",
        ] {
            let state = TrayState::parse(name);
            assert!(state.tooltip().starts_with("Santro: "));
            assert_eq!(orb_rgba(state.color(), 16).len(), 16 * 16 * 4);
        }
        assert_eq!(TrayState::parse("disabled"), TrayState::Off);
        assert_ne!(TrayState::Muted.color(), TrayState::Idle.color());
    }

    #[test]
    fn orb_is_opaque_inside_and_clear_at_the_corners() {
        let size = 32;
        let pixels = orb_rgba([1, 2, 3], size);
        let alpha = |x: u32, y: u32| pixels[((y * size + x) * 4 + 3) as usize];
        assert_eq!(alpha(16, 16), 255);
        assert_eq!(alpha(0, 0), 0);
        assert_eq!(&pixels[0..3], &[1, 2, 3]);
    }
}
