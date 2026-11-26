#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod token;

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![token::get_token, token::get_benchmark])
        .run(tauri::generate_context!())
        .expect("could not start Santro Desktop");
}
