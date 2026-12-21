pub mod db;
pub mod ipc;
pub mod models;
pub mod redact;
pub mod sidecar;
pub mod updater;
pub mod vault;

use ipc::{load_settings, AppState};
use redact::LogBuffer;
use sidecar::SidecarManager;
use std::fs::{self, File};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager, WindowEvent,
};
use vault::{KeychainSecretProvider, Vault};

struct InstanceLock {
    _file: File,
}

#[cfg(unix)]
fn acquire_instance_lock(data_dir: &Path) -> Result<InstanceLock, String> {
    use std::os::unix::io::AsRawFd;
    fs::create_dir_all(data_dir).map_err(|e| format!("failed to create data dir: {e}"))?;
    let lock_path = data_dir.join("app.lock");
    let file = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .read(true)
        .open(&lock_path)
        .map_err(|e| format!("failed to open lock file: {e}"))?;
    let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
    if rc != 0 {
        return Err("Another instance of reelgate is already running.".to_string());
    }
    Ok(InstanceLock { _file: file })
}

#[cfg(not(unix))]
fn acquire_instance_lock(data_dir: &Path) -> Result<InstanceLock, String> {
    fs::create_dir_all(data_dir).map_err(|e| format!("failed to create data dir: {e}"))?;
    let lock_path = data_dir.join("app.lock");
    let file = File::options()
        .create(true)
        .truncate(false)
        .write(true)
        .read(true)
        .open(&lock_path)
        .map_err(|e| format!("failed to open lock file: {e}"))?;
    Ok(InstanceLock { _file: file })
}

fn ensure_secure_dirs(data_dir: &Path) {
    let _ = fs::create_dir_all(data_dir);
    let _ = fs::create_dir_all(data_dir.join("tmp"));
    let _ = fs::create_dir_all(data_dir.join("bin"));
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(data_dir, fs::Permissions::from_mode(0o700));
        let _ = fs::set_permissions(data_dir.join("tmp"), fs::Permissions::from_mode(0o700));
    }
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
    }
}

pub fn run() {
    let _ = tracing_subscriber::fmt::try_init();
    let is_quitting = Arc::new(AtomicBool::new(false));
    let is_quitting_win = is_quitting.clone();

    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .setup(move |app| {
            let data_dir = app
                .path()
                .app_data_dir()
                .map_err(|e| format!("failed to resolve app data dir: {e}"))?;
            ensure_secure_dirs(&data_dir);

            let lock = acquire_instance_lock(&data_dir)?;
            app.manage(lock);

            let resource_dir = app.path().resource_dir().ok();
            let settings = load_settings(&data_dir);
            let provider = KeychainSecretProvider;
            let vault = Arc::new(
                Vault::open(&data_dir, &provider)
                    .map_err(|e| format!("failed to open encrypted vault: {e}"))?,
            );
            let log_buffer = Arc::new(LogBuffer::new());
            let sidecar = Arc::new(SidecarManager::new(
                data_dir.clone(),
                resource_dir,
                vault.clone(),
                log_buffer.clone(),
                settings.mcp_port,
            ));

            let app_handle = app.handle().clone();
            let sidecar_for_handle = sidecar.clone();
            tauri::async_runtime::spawn(async move {
                sidecar_for_handle.set_app_handle(app_handle).await;
            });

            app.manage(AppState {
                data_dir,
                vault,
                sidecar: sidecar.clone(),
                log_buffer,
            });

            let show_item = MenuItem::with_id(app, "show", "Show Window", true, None::<&str>)?;
            let restart_item =
                MenuItem::with_id(app, "restart", "Restart Server", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "Quit reelgate", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show_item, &restart_item, &quit_item])?;

            let mut tray_builder = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("reelgate")
                .show_menu_on_left_click(false)
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                });

            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }

            let is_quitting_menu = is_quitting.clone();
            let sidecar_menu = sidecar.clone();
            tray_builder
                .on_menu_event(move |app, event| match event.id.as_ref() {
                    "show" => show_main_window(app),
                    "restart" => {
                        let sc = sidecar_menu.clone();
                        tauri::async_runtime::spawn(async move {
                            let _ = sc.restart().await;
                        });
                    }
                    "quit" => {
                        is_quitting_menu.store(true, Ordering::SeqCst);
                        let sc = sidecar_menu.clone();
                        let app_exit = app.clone();
                        tauri::async_runtime::spawn(async move {
                            let _ = sc.stop().await;
                            app_exit.exit(0);
                        });
                    }
                    _ => {}
                })
                .build(app)?;

            Ok(())
        })
        .on_window_event(move |window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if !is_quitting_win.load(Ordering::SeqCst) {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            ipc::server_start,
            ipc::server_stop,
            ipc::server_restart,
            ipc::server_status,
            ipc::set_server_port,
            ipc::pick_free_port,
            ipc::get_mcp_connection_info,
            ipc::rotate_mcp_token,
            ipc::list_accounts,
            ipc::account_add,
            ipc::account_update_settings,
            ipc::account_delete,
            ipc::account_test_login,
            ipc::account_submit_challenge,
            ipc::list_jobs,
            ipc::get_job,
            ipc::approve_job,
            ipc::update_job_cover,
            ipc::reject_job,
            ipc::cancel_job,
            ipc::check_ytdlp_update,
            ipc::update_ytdlp,
            ipc::get_recent_logs,
            ipc::export_diagnostics,
        ])
        .run(tauri::generate_context!())
        .expect("error while running reelgate");
}
