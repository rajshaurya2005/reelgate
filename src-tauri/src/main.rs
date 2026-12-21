#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    insta_agent_lib::run();
}
