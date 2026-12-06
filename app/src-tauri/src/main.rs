#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod desktop;
mod token;

use tauri_plugin_autostart::MacosLauncher;

fn main() {
    tauri::Builder::default()
        // A second launch focuses the running app instead of starting another one.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            desktop::show_main(app);
        }))
        .plugin(tauri_plugin_window_state::Builder::default().build())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_store::Builder::default().build())
        // Off until the user turns it on in Settings → Desktop.
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            None,
        ))
        .setup(|app| {
            desktop::build_tray(app.handle())?;
            Ok(())
        })
        .on_window_event(desktop::on_window_event)
        .invoke_handler(tauri::generate_handler![
            token::get_token,
            token::get_benchmark,
            desktop::toggle_main,
            desktop::show_main_window,
            desktop::toggle_mini,
            desktop::set_tray_state,
            desktop::set_tray_mode,
        ])
        .run(tauri::generate_context!())
        .expect("could not start Santro Desktop");
}
