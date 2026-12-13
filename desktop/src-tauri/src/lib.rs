use serde::Deserialize;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, RunEvent, Url};
use tauri_plugin_opener::OpenerExt;

#[cfg(target_os = "windows")]
use std::os::windows::process::CommandExt;

#[cfg(target_os = "windows")]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[derive(Default)]
struct EngineState {
    child: Option<Child>,
    url: Option<String>,
    data_dir: Option<String>,
    splash_url: Option<String>,
    generation: u64,
}

#[derive(Clone)]
struct EngineSupervisor {
    state: Arc<Mutex<EngineState>>,
    lifecycle: Arc<Mutex<()>>,
}

impl EngineSupervisor {
    fn new() -> Self {
        Self {
            state: Arc::new(Mutex::new(EngineState::default())),
            lifecycle: Arc::new(Mutex::new(())),
        }
    }
}

struct RuntimePaths {
    python_bin: PathBuf,
    boot_script: PathBuf,
    portable_data: Option<PathBuf>,
}

#[derive(Deserialize)]
struct ReadyPayload {
    url: String,
    #[serde(rename = "dataDir")]
    data_dir: Option<String>,
}

#[derive(Deserialize)]
struct ErrorPayload {
    message: String,
    #[serde(rename = "dataDir")]
    data_dir: Option<String>,
}

fn python_exe_name() -> &'static str {
    if cfg!(target_os = "windows") {
        "python.exe"
    } else {
        "python3"
    }
}

fn locate_portable_beside_exe() -> Option<RuntimePaths> {
    let exe = std::env::current_exe().ok()?;
    let exe_dir = exe.parent()?;
    let rt = exe_dir.join("runtime");
    let boot = rt.join("boot_desktop.py");
    if !boot.exists() {
        return None;
    }
    let bundled_py = rt.join("python").join(python_exe_name());
    let python_bin = if bundled_py.exists() {
        bundled_py
    } else {
        PathBuf::from(python_exe_name())
    };
    let portable_data = if exe_dir.join("portable.flag").exists() || exe_dir.join("data").exists() {
        Some(exe_dir.join("data"))
    } else {
        None
    };
    Some(RuntimePaths {
        python_bin,
        boot_script: boot,
        portable_data,
    })
}

fn locate_runtime() -> Option<RuntimePaths> {
    if let Some(portable) = locate_portable_beside_exe() {
        return Some(portable);
    }
    #[cfg(debug_assertions)]
    {
        Some(dev_runtime_paths())
    }
    #[cfg(not(debug_assertions))]
    {
        // Release 构建绝不回退到编译期开发机路径：找不到同级 runtime/ 时由调用方提示用户解压。
        None
    }
}

#[cfg(debug_assertions)]
fn dev_runtime_paths() -> RuntimePaths {
    let dev_boot = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("scripts")
        .join("boot_desktop.py");
    let dev_data = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("..")
        .join("..")
        .join("workspace");
    // 可用 KNET_PYTHON 覆盖；否则按当前用户目录推导，避免把开发机路径写进仓库。
    let dsh_py = std::env::var_os("KNET_PYTHON")
        .map(PathBuf::from)
        .unwrap_or_else(|| {
            let home = std::env::var_os("USERPROFILE")
                .or_else(|| std::env::var_os("HOME"))
                .map(PathBuf::from)
                .unwrap_or_default();
            home.join(".dsh")
                .join("dsh-runtimes")
                .join("dsh-primary-runtime")
                .join("dependencies")
                .join("python")
                .join("python.exe")
        });
    let python_bin = if dsh_py.exists() {
        dsh_py
    } else {
        PathBuf::from(python_exe_name())
    };
    RuntimePaths {
        python_bin,
        boot_script: dev_boot,
        portable_data: Some(dev_data),
    }
}

fn resolve_expected_data_dir(rt: &RuntimePaths) -> Option<String> {
    if let Ok(explicit) = std::env::var("KNET_DATA_DIR") {
        let trimmed = explicit.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    if let Some(dir) = &rt.portable_data {
        return Some(dir.to_string_lossy().into_owned());
    }
    #[cfg(target_os = "windows")]
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        return Some(
            PathBuf::from(local)
                .join("knet-studio")
                .to_string_lossy()
                .into_owned(),
        );
    }
    None
}

fn build_engine_command(rt: &RuntimePaths) -> Command {
    let mut cmd = Command::new(&rt.python_bin);
    // 跨机隔离：宿主机的 PYTHONHOME/PYTHONPATH 会让内置 python.exe 在进入脚本前直接崩溃，
    // 并串入 %APPDATA%\Python 用户包；-s 与 PYTHONNOUSERSITE 一起彻底隔离用户 site-packages。
    cmd.env_remove("PYTHONHOME").env_remove("PYTHONPATH");
    cmd.arg("-s");
    cmd.arg("-u").arg(&rt.boot_script);
    cmd.env("PYTHONNOUSERSITE", "1");
    cmd.env("PYTHONUTF8", "1");
    cmd.env("PYTHONIOENCODING", "utf-8");
    cmd.env("PYTHONUNBUFFERED", "1");
    cmd.env("PYTHONDONTWRITEBYTECODE", "1");
    if let Some(data_dir) = &rt.portable_data {
        if std::env::var_os("KNET_DATA_DIR").is_none() {
            cmd.env("KNET_DATA_DIR", data_dir);
        }
    }
    cmd
}

fn stop_engine(state: &Arc<Mutex<EngineState>>) {
    if let Ok(mut guard) = state.lock() {
        guard.generation = guard.generation.wrapping_add(1);
        if let Some(mut child) = guard.child.take() {
            let pid = child.id();
            // Closing stdin signals `boot_desktop.py` to shutdown HTTP & close SQLite cleanly.
            drop(child.stdin.take());
            for _ in 0..40 {
                if let Ok(Some(_)) = child.try_wait() {
                    guard.url = None;
                    return;
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            #[cfg(target_os = "windows")]
            {
                let mut kill_cmd = Command::new("taskkill");
                kill_cmd
                    .args(["/PID", &pid.to_string(), "/T", "/F"])
                    .creation_flags(CREATE_NO_WINDOW)
                    .stdout(Stdio::null())
                    .stderr(Stdio::null());
                let _ = kill_cmd.status();
            }
            #[cfg(not(target_os = "windows"))]
            {
                let _ = child.kill();
            }
            let _ = child.wait();
        }
        guard.url = None;
    }
}

fn show_main_window(app: &AppHandle) {
    if let Some(win) = app.get_webview_window("main") {
        let _ = win.unminimize();
        let _ = win.show();
        let _ = win.set_focus();
    }
}

fn default_splash_url() -> &'static str {
    #[cfg(target_os = "windows")]
    {
        "http://tauri.localhost/index.html"
    }
    #[cfg(not(target_os = "windows"))]
    {
        "tauri://localhost/index.html"
    }
}

fn is_valid_splash_url(url: &str) -> bool {
    url.starts_with("http://tauri.localhost")
        || url.starts_with("https://tauri.localhost")
        || url.starts_with("tauri://localhost")
}

fn build_splash_url(state: &Arc<Mutex<EngineState>>, key: &str, value: &str) -> Option<Url> {
    let base = state
        .lock()
        .ok()
        .and_then(|g| g.splash_url.clone())
        .filter(|u| is_valid_splash_url(u))
        .unwrap_or_else(|| default_splash_url().to_string());
    let mut parsed = Url::parse(&base).ok()?;
    parsed.set_query(None);
    parsed.set_fragment(None);
    let clipped: String = value.chars().take(1400).collect();
    parsed.query_pairs_mut().append_pair(key, &clipped);
    Some(parsed)
}

fn report_boot_error(app: &AppHandle, state: &Arc<Mutex<EngineState>>, message: &str) {
    show_main_window(app);
    if let Some(win) = app.get_webview_window("main") {
        if let Some(parsed) = build_splash_url(state, "err", message) {
            let _ = win.navigate(parsed);
        }
        let js_msg = serde_json::to_string(message).unwrap_or_else(|_| "\"启动失败\"".into());
        let _ = win.eval(&format!(
            "window.__setBootError && window.__setBootError({js_msg});"
        ));
    }
}

fn reset_to_splash(app: &AppHandle, state: &Arc<Mutex<EngineState>>, status: &str) {
    if let Some(win) = app.get_webview_window("main") {
        if let Some(parsed) = build_splash_url(state, "status", status) {
            let _ = win.navigate(parsed);
        }
        let js_msg = serde_json::to_string(status).unwrap_or_else(|_| "\"正在重启后端…\"".into());
        let _ = win.eval(&format!(
            "window.__setBootStatus && window.__setBootStatus({js_msg});"
        ));
    }
}

fn is_current_generation(state: &Arc<Mutex<EngineState>>, gen: u64) -> bool {
    state.lock().map(|g| g.generation == gen).unwrap_or(false)
}

fn spawn_engine(app: AppHandle, sup: EngineSupervisor) {
    let _life_guard = sup.lifecycle.lock().unwrap_or_else(|e| e.into_inner());
    let state = sup.state.clone();
    stop_engine(&state);
    let rt = match locate_runtime() {
        Some(rt) => rt,
        None => {
            report_boot_error(
                &app,
                &state,
                "未在程序同级找到 runtime/ 目录。如果您是在压缩包（ZIP）预览窗口中直接双击运行，\
                 请先完整解压整个文件夹后再运行 knet-studio.exe。",
            );
            return;
        }
    };
    let expected_data_dir = resolve_expected_data_dir(&rt);
    let my_gen = if let Ok(mut guard) = state.lock() {
        if expected_data_dir.is_some() {
            guard.data_dir = expected_data_dir;
        }
        guard.generation = guard.generation.wrapping_add(1);
        guard.generation
    } else {
        0
    };

    if !rt.boot_script.exists() {
        report_boot_error(
            &app,
            &state,
            &format!("找不到引擎启动脚本：{}", rt.boot_script.display()),
        );
        return;
    }

    let mut cmd = build_engine_command(&rt);
    cmd.stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    #[cfg(target_os = "windows")]
    cmd.creation_flags(CREATE_NO_WINDOW);

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(err) => {
            report_boot_error(
                &app,
                &state,
                &format!("无法启动内置 Python 运行时 ({}): {}", rt.python_bin.display(), err),
            );
            return;
        }
    };

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    if let Ok(mut guard) = state.lock() {
        guard.child = Some(child);
    }

    let err_reported = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let err_reported_stderr = err_reported.clone();

    if let Some(err_stream) = stderr {
        let app_err = app.clone();
        let state_err = state.clone();
        std::thread::spawn(move || {
            let reader = BufReader::new(err_stream);
            for line in reader.lines().map_while(Result::ok) {
                if !is_current_generation(&state_err, my_gen) {
                    break;
                }
                if let Some(json_str) = line.strip_prefix("KNET_ERROR ") {
                    if let Ok(payload) = serde_json::from_str::<ErrorPayload>(json_str) {
                        if let Some(dir) = payload.data_dir {
                            if let Ok(mut guard) = state_err.lock() {
                                guard.data_dir = Some(dir);
                            }
                        }
                        err_reported_stderr.store(true, std::sync::atomic::Ordering::SeqCst);
                        report_boot_error(&app_err, &state_err, &payload.message);
                    }
                }
            }
        });
    }

    if let Some(out_stream) = stdout {
        let app_ok = app.clone();
        let state_ok = state.clone();
        std::thread::spawn(move || {
            let reader = BufReader::new(out_stream);
            let mut got_ready = false;
            for line in reader.lines().map_while(Result::ok) {
                if !is_current_generation(&state_ok, my_gen) {
                    break;
                }
                if let Some(status_msg) = line.strip_prefix("KNET_STATUS ") {
                    if let Some(win) = app_ok.get_webview_window("main") {
                        let js_msg =
                            serde_json::to_string(status_msg).unwrap_or_else(|_| "\"正在启动…\"".into());
                        let _ = win.eval(&format!(
                            "window.__setBootStatus && window.__setBootStatus({js_msg});"
                        ));
                    }
                    continue;
                }
                if let Some(json_str) = line.strip_prefix("KNET_READY ") {
                    if let Ok(payload) = serde_json::from_str::<ReadyPayload>(json_str) {
                        got_ready = true;
                        if let Ok(mut guard) = state_ok.lock() {
                            guard.url = Some(payload.url.clone());
                            if payload.data_dir.is_some() {
                                guard.data_dir = payload.data_dir.clone();
                            }
                        }
                        if let (Some(win), Ok(parsed)) = (
                            app_ok.get_webview_window("main"),
                            Url::parse(&payload.url),
                        ) {
                            let _ = win.navigate(parsed);
                        }
                    }
                }
            }
            if !got_ready
                && !err_reported.load(std::sync::atomic::Ordering::SeqCst)
                && is_current_generation(&state_ok, my_gen)
            {
                report_boot_error(
                    &app_ok,
                    &state_ok,
                    "本地引擎意外退出，未能完成启动。请查看 data/logs/engine.log 或重启后端。",
                );
            }
        });
    }
}

pub fn run() {
    #[cfg(target_os = "windows")]
    if std::env::var_os("WEBVIEW2_USER_DATA_FOLDER").is_none() {
        if let Some(rt) = locate_portable_beside_exe() {
            if let Some(data_dir) = rt.portable_data {
                let webview_dir = data_dir.join("webview");
                let _ = std::fs::create_dir_all(&webview_dir);
                std::env::set_var("WEBVIEW2_USER_DATA_FOLDER", webview_dir);
            }
        }
    }

    let supervisor = EngineSupervisor::new();
    let sup_for_setup = supervisor.clone();
    let sup_for_exit = supervisor.clone();

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            show_main_window(app);
        }))
        .setup(move |app| {
            let handle = app.handle().clone();
            let open_item = MenuItem::with_id(app, "open", "打开 knet 工作台", true, None::<&str>)?;
            let browser_item =
                MenuItem::with_id(app, "browser", "在默认浏览器中打开", true, None::<&str>)?;
            let data_item =
                MenuItem::with_id(app, "data", "打开本地数据目录", true, None::<&str>)?;
            let restart_item =
                MenuItem::with_id(app, "restart", "重启本地引擎", true, None::<&str>)?;
            let quit_item = MenuItem::with_id(app, "quit", "退出 knet", true, None::<&str>)?;
            let menu = Menu::with_items(
                app,
                &[
                    &open_item,
                    &browser_item,
                    &data_item,
                    &restart_item,
                    &quit_item,
                ],
            )?;

            let tray_sup = sup_for_setup.clone();
            let mut tray_builder = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("knet · Agent 知识树网");
            if let Some(icon) = app.default_window_icon() {
                tray_builder = tray_builder.icon(icon.clone());
            }
            let _ = tray_builder
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        show_main_window(tray.app_handle());
                    }
                })
                .on_menu_event(move |app, event| match event.id.as_ref() {
                    "open" => show_main_window(app),
                    "browser" => {
                        let url = tray_sup
                            .state
                            .lock()
                            .ok()
                            .and_then(|g| g.url.clone())
                            .unwrap_or_else(|| "http://127.0.0.1:8765".into());
                        let _ = app.opener().open_url(url, None::<&str>);
                    }
                    "data" => {
                        if let Some(dir) =
                            tray_sup.state.lock().ok().and_then(|g| g.data_dir.clone())
                        {
                            let _ = app.opener().open_path(dir, None::<&str>);
                        }
                    }
                    "restart" => {
                        show_main_window(app);
                        reset_to_splash(app, &tray_sup.state, "正在重启本地知识图谱引擎…");
                        let app_bg = app.clone();
                        let sup_bg = tray_sup.clone();
                        std::thread::spawn(move || {
                            spawn_engine(app_bg, sup_bg);
                        });
                    }
                    "quit" => {
                        stop_engine(&tray_sup.state);
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app);

            if let Ok(mut guard) = sup_for_setup.state.lock() {
                let initial = app
                    .get_webview_window("main")
                    .and_then(|win| win.url().ok())
                    .map(|u| u.to_string())
                    .filter(|u| is_valid_splash_url(u))
                    .unwrap_or_else(|| default_splash_url().to_string());
                guard.splash_url = Some(initial);
            }
            let sup_boot = sup_for_setup.clone();
            std::thread::spawn(move || {
                spawn_engine(handle, sup_boot);
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building knet Studio desktop app");

    app.run(move |_app, event| {
        if let RunEvent::Exit = event {
            stop_engine(&sup_for_exit.state);
        }
    });
}
