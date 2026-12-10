// No console window in release builds.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod audio;
mod history;
mod keyhook;
mod overlay;
mod packaged;
mod paste;
mod press;
mod secrets;
mod settings;
mod sidecar;

use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use serde_json::{json, Value};
use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, WindowEvent};
use tauri_plugin_global_shortcut::{GlobalShortcutExt, ShortcutState};

use press::{Action, PressLogic};
use settings::Settings;
use sidecar::{engine_dir, frame, Sidecar};

/// Floating bar window sizes in logical pixels (room around the pill for its shadow).
const BAR_W: f64 = 600.0;
const BAR_H: f64 = 96.0;
/// Distance from the bottom of the screen, clearing a standard 48 px taskbar.
const TASKBAR_GAP: f64 = 56.0;

/// Time spent talking in the current dictation, not counting pauses.
struct Clock {
    started: Instant,
    paused_total: Duration,
    paused_at: Option<Instant>,
}

impl Clock {
    fn new() -> Self {
        Self { started: Instant::now(), paused_total: Duration::ZERO, paused_at: None }
    }
    fn elapsed(&self) -> Duration {
        let now = Instant::now();
        let paused = self.paused_total + self.paused_at.map(|t| now - t).unwrap_or_default();
        now.saturating_duration_since(self.started).saturating_sub(paused)
    }
    fn set_paused(&mut self, on: bool) {
        match (on, self.paused_at) {
            (true, None) => self.paused_at = Some(Instant::now()),
            (false, Some(t)) => {
                self.paused_total += Instant::now() - t;
                self.paused_at = None;
            }
            _ => {}
        }
    }
}

struct Shared {
    sidecar: Mutex<Sidecar>,
    recorder: Mutex<Option<audio::Recorder>>,
    press: Mutex<PressLogic>,
    settings: Mutex<Settings>,
    settings_path: PathBuf,
    history_path: PathBuf,
    /// The app's data folder: history, word list, audio kept when transcription failed.
    data_dir: PathBuf,
    hook_installed: AtomicBool,
    clock: Mutex<Option<Clock>>,
    /// A dictation was started and its result has not arrived yet.
    in_flight: AtomicBool,
    /// The engine's latest live transcript, kept in case the engine dies before the result.
    last_interim: Mutex<String>,
    /// Bumped whenever the bar changes, so a delayed hide never hides a newer dictation.
    bar_gen: AtomicU64,
}

fn status(app: &AppHandle, kind: &str, label: &str) {
    let hotkey = app.state::<Shared>().settings.lock().unwrap().label();
    let _ = app.emit("status", json!({ "kind": kind, "label": label, "hotkey": hotkey }));
}

fn engine_args(st: &Shared, s: &Settings) -> Vec<String> {
    let mut args = s.engine_args();
    args.push("--history".into());
    args.push(st.history_path.display().to_string());
    args.push("--terms".into());
    args.push(settings::words_path(&st.data_dir).display().to_string());
    args.push("--save-failed".into());
    args.push(st.data_dir.join("failed-audio").display().to_string());
    args
}

// ------------------------------------------------------------------ floating bar

fn bar_state(app: &AppHandle, state: &str, message: &str, fresh: bool) -> u64 {
    let gen = app.state::<Shared>().bar_gen.fetch_add(1, Ordering::SeqCst) + 1;
    let _ = app.emit("bar", json!({ "state": state, "message": message, "fresh": fresh }));
    gen
}

/// Where the bar goes, in physical pixels: (x, y, width, height): bottom centre of the
/// screen, above the taskbar.
fn bar_rect(mon_x: i32, mon_y: i32, mon_w: u32, mon_h: u32, scale: f64) -> (i32, i32, u32, u32) {
    let (w, h) = ((BAR_W * scale).round() as i32, (BAR_H * scale).round() as i32);
    let above_taskbar = (TASKBAR_GAP * scale).round() as i32;
    let x = mon_x + (mon_w as i32 - w) / 2;
    let y = mon_y + mon_h as i32 - h - above_taskbar;
    (x, y, w as u32, h as u32)
}

/// Size, place and show the bar without taking focus, on the screen the mouse is on.
fn bar_show(app: &AppHandle) {
    let Some(w) = app.get_webview_window("bar") else { return };
    let cursor_monitor = app.cursor_position().ok().and_then(|p| app.monitor_from_point(p.x, p.y).ok().flatten());
    if let Some(m) = cursor_monitor.or_else(|| app.primary_monitor().ok().flatten()) {
        let (pos, size) = (m.position(), m.size());
        let (x, y, bw, bh) = bar_rect(pos.x, pos.y, size.width, size.height, m.scale_factor());
        let _ = w.set_size(PhysicalSize::new(bw, bh));
        let _ = w.set_position(PhysicalPosition::new(x, y));
    }
    #[cfg(windows)]
    {
        match w.hwnd() {
            Ok(h) => overlay::show_no_activate(h.0 as isize),
            Err(_) => {
                let _ = w.show();
            }
        }
    }
    #[cfg(not(windows))]
    {
        let _ = w.show();
    }
}

/// Hide the bar completely: it only appears while dictating. Dictate stays in the tray.
fn bar_hide(app: &AppHandle) {
    bar_state(app, "hidden", "", false);
    if let Some(w) = app.get_webview_window("bar") {
        let _ = w.hide();
    }
}

/// After a result has been shown for `ms`, hide the bar, unless a newer dictation began.
fn bar_hide_after(app: &AppHandle, gen: u64, ms: u64) {
    let app = app.clone();
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_millis(ms));
        if app.state::<Shared>().bar_gen.load(Ordering::SeqCst) == gen {
            bar_hide(&app);
        }
    });
}

/// Voice level and timer for the bar, 20 times a second while the microphone is open.
fn start_level_ticker(app: &AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(50));
        let st = app.state::<Shared>();
        let (level, paused) = match st.recorder.lock().unwrap().as_ref() {
            Some(r) => (r.controls.level(), r.controls.is_paused()),
            None => return,
        };
        let elapsed = st.clock.lock().unwrap().as_ref().map(|c| c.elapsed()).unwrap_or_default();
        let _ = app.emit("bar-level", json!({ "level": level, "paused": paused, "elapsed_ms": elapsed.as_millis() as u64 }));
    });
}

// ------------------------------------------------------------------ engine

fn unix_now() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// Handle one line from the engine. Runs on the sidecar reader thread.
fn on_engine_line(app: &AppHandle, v: Value) {
    let st = app.state::<Shared>();
    match v["type"].as_str() {
        Some("ready") => status(app, "idle", "ready"),
        Some("interim") => {
            let t = v["text"].as_str().unwrap_or("");
            *st.last_interim.lock().unwrap() = t.to_string();
            let _ = app.emit("interim", t);
        }
        Some("result") => {
            st.in_flight.store(false, Ordering::SeqCst);
            let text = v["text"].as_str().unwrap_or("").to_string();
            let _ = app.emit("result", v.clone());
            let _ = app.emit("history-changed", ());
            if !text.is_empty() {
                // a click on the bar may have taken focus: give it back before typing
                if overlay::restore_target() {
                    std::thread::sleep(Duration::from_millis(120));
                }
                match paste::paste(&text) {
                    Ok(()) => {
                        status(app, "done", "pasted");
                        let g = bar_state(app, "done", "Typed", false);
                        bar_hide_after(app, g, 500);
                    }
                    Err(e) => {
                        status(app, "error", &format!("paste failed: {e}"));
                        let g = bar_state(app, "error", "Couldn't type it. Copy it from History", false);
                        bar_hide_after(app, g, 5000);
                    }
                }
            } else if v["error"].is_string() {
                let missing_key = v.to_string().contains("API_KEY is not set");
                let msg = if missing_key { "Add your API keys in Settings" } else { "No text. See History for details" };
                status(app, "error", if missing_key { "API keys needed: open Settings" } else { "no text (see below)" });
                let g = bar_state(app, "error", msg, false);
                bar_hide_after(app, g, 5000);
            } else {
                status(app, "idle", "nothing heard");
                let g = bar_state(app, "done", "Nothing heard", false);
                bar_hide_after(app, g, 900);
            }
        }
        Some("error") => status(app, "error", v["message"].as_str().unwrap_or("engine error")),
        _ => {}
    }
}

/// The engine process ended. If that happened mid-dictation, keep what it had heard so far.
fn on_engine_exit(app: &AppHandle) {
    let st = app.state::<Shared>();
    let was_dictating = st.in_flight.swap(false, Ordering::SeqCst);
    if let Some(rec) = st.recorder.lock().unwrap().take() {
        rec.stop();
    }
    *st.clock.lock().unwrap() = None;
    st.press.lock().unwrap().reset();
    let heard = std::mem::take(&mut *st.last_interim.lock().unwrap());
    if was_dictating {
        let mut msg = "The engine stopped during this dictation".to_string();
        if !heard.trim().is_empty() {
            let rec = json!({
                "time_unix": unix_now(), "text": heard, "raw": heard,
                "note": "the engine stopped during this dictation: this is its live transcript, not cleaned up",
            });
            match history::append(&st.history_path, &rec) {
                Ok(()) => msg = "Engine stopped. What it heard is in History".into(),
                Err(e) => eprintln!("{e}"),
            }
            let _ = app.emit("history-changed", ());
        }
        let g = bar_state(app, "error", &msg, false);
        bar_hide_after(app, g, 6000);
    }
    status(app, "error", "engine stopped; it restarts on the next dictation");
}

fn engine_sender(app: &AppHandle) -> Result<std::sync::mpsc::Sender<Vec<u8>>, String> {
    let st = app.state::<Shared>();
    let mut sc = st.sidecar.lock().unwrap();
    let (a1, a2) = (app.clone(), app.clone());
    sc.ensure_running(move |v| on_engine_line(&a1, v), move || on_engine_exit(&a2), secrets::engine_env)
}

fn start_dictation(app: &AppHandle) {
    let st = app.state::<Shared>();
    overlay::remember_target();
    let tx = match engine_sender(app) {
        Ok(tx) => tx,
        Err(e) => {
            st.press.lock().unwrap().reset();
            status(app, "error", &e);
            return;
        }
    };
    let _ = tx.send(frame(b'S', json!({ "sample_rate": audio::TARGET_RATE }).to_string().as_bytes()));
    match audio::Recorder::start(tx.clone()) {
        Ok(rec) => {
            st.last_interim.lock().unwrap().clear();
            st.in_flight.store(true, Ordering::SeqCst);
            *st.clock.lock().unwrap() = Some(Clock::new());
            *st.recorder.lock().unwrap() = Some(rec);
            status(app, "listening", "listening");
            bar_state(app, "listening", "", true);
            bar_show(app);
            start_level_ticker(app);
        }
        Err(e) => {
            let _ = tx.send(frame(b'C', b""));
            st.press.lock().unwrap().reset();
            status(app, "error", &e);
            let g = bar_state(app, "error", "Microphone unavailable", false);
            bar_show(app);
            bar_hide_after(app, g, 4000);
        }
    }
}

fn stop_dictation(app: &AppHandle) {
    let st = app.state::<Shared>();
    let rec = st.recorder.lock().unwrap().take();
    if let Some(rec) = rec {
        rec.stop(); // all audio frames are queued once this returns
        *st.clock.lock().unwrap() = None;
        if let Ok(tx) = engine_sender(app) {
            let _ = tx.send(frame(b'E', b""));
        }
        status(app, "working", "transcribing");
        bar_state(app, "working", "Fixing grammar…", false);
    }
}

fn cancel_dictation(app: &AppHandle, why: &str) {
    let st = app.state::<Shared>();
    let rec = st.recorder.lock().unwrap().take();
    if let Some(rec) = rec {
        rec.stop();
        *st.clock.lock().unwrap() = None;
        st.in_flight.store(false, Ordering::SeqCst);
        if let Ok(tx) = engine_sender(app) {
            let _ = tx.send(frame(b'C', b""));
        }
        let g = bar_state(app, "done", "Cancelled", false);
        bar_hide_after(app, g, 700);
    }
    status(app, "idle", why);
}

fn run_action(app: &AppHandle, action: Action) {
    match action {
        Action::Start => start_dictation(app),
        Action::Stop => stop_dictation(app),
        Action::Cancel => cancel_dictation(app, "cancelled (shortcut)"),
        Action::None => {}
    }
}

/// The bar's buttons: pause / resume, finish, cancel.
#[tauri::command]
async fn bar_action(app: AppHandle, action: String) -> Result<(), String> {
    let st = app.state::<Shared>();
    match action.as_str() {
        "pause" => {
            let paused = {
                let guard = st.recorder.lock().unwrap();
                let Some(rec) = guard.as_ref() else { return Ok(()) };
                let p = !rec.controls.is_paused();
                rec.controls.set_paused(p);
                p
            };
            if let Some(c) = st.clock.lock().unwrap().as_mut() {
                c.set_paused(paused);
            }
            status(&app, "listening", if paused { "paused" } else { "listening" });
            bar_state(&app, if paused { "paused" } else { "listening" }, "", false);
        }
        "finish" => {
            st.press.lock().unwrap().reset();
            stop_dictation(&app);
        }
        "cancel" => {
            st.press.lock().unwrap().reset();
            cancel_dictation(&app, "cancelled");
        }
        other => return Err(format!("unknown bar action {other}")),
    }
    overlay::restore_target();
    Ok(())
}

#[tauri::command]
fn get_history(app: AppHandle, limit: Option<usize>) -> Vec<Value> {
    history::read(&app.state::<Shared>().history_path, limit.unwrap_or(500))
}

#[tauri::command]
fn clear_history(app: AppHandle) -> Result<usize, String> {
    let n = history::clear(&app.state::<Shared>().history_path)?;
    let _ = app.emit("history-changed", ());
    Ok(n)
}

/// The engine appends to History while a dictation finishes: don't rewrite the file then.
fn history_editable(app: &AppHandle) -> Result<(), String> {
    if app.state::<Shared>().in_flight.load(Ordering::SeqCst) {
        return Err("A dictation is being saved; try again in a moment".into());
    }
    Ok(())
}

/// Delete one History entry (as `get_history` returned it). Returns what Undo needs.
#[tauri::command]
fn delete_history_entry(app: AppHandle, entry: Value) -> Result<Value, String> {
    history_editable(&app)?;
    let removed = history::delete(&app.state::<Shared>().history_path, &entry)?;
    let _ = app.emit("history-changed", ());
    Ok(json!({ "line": entry["_line"], "removed": removed }))
}

#[tauri::command]
fn restore_history_entry(app: AppHandle, line: usize, removed: String) -> Result<(), String> {
    history_editable(&app)?;
    history::restore(&app.state::<Shared>().history_path, line, &removed)?;
    let _ = app.emit("history-changed", ());
    Ok(())
}

#[tauri::command]
fn undo_clear_history(app: AppHandle) -> Result<usize, String> {
    let n = history::undo_clear(&app.state::<Shared>().history_path)?;
    let _ = app.emit("history-changed", ());
    Ok(n)
}

/// Which keys are stored. Only yes/no: a stored key is never sent to the window.
fn api_key_status() -> Vec<Value> {
    secrets::KEYS
        .iter()
        .map(|(id, label, required)| json!({ "id": id, "label": label, "required": required, "saved": secrets::get(id).is_some() }))
        .collect()
}

/// The engine reads the keys when it starts: restart it so a changed key is used at once.
fn restart_engine(app: &AppHandle) -> Result<(), String> {
    let st = app.state::<Shared>();
    if st.recorder.lock().unwrap().is_some() || st.in_flight.load(Ordering::SeqCst) {
        return Err("finish the current dictation first".into());
    }
    st.sidecar.lock().unwrap().shutdown();
    engine_sender(app).map(|_| ())
}

#[tauri::command]
async fn save_api_key(app: AppHandle, name: String, value: String) -> Result<Vec<Value>, String> {
    if !secrets::is_known(&name) {
        return Err(format!("unknown key {name}"));
    }
    let value = secrets::check(&value)?;
    secrets::set(&name, &value)?;
    restart_engine(&app)?;
    Ok(api_key_status())
}

#[tauri::command]
async fn remove_api_key(app: AppHandle, name: String) -> Result<Vec<Value>, String> {
    if !secrets::is_known(&name) {
        return Err(format!("unknown key {name}"));
    }
    secrets::delete(&name)?;
    restart_engine(&app)?;
    Ok(api_key_status())
}

#[tauri::command]
fn copy_text(text: String) -> Result<(), String> {
    arboard::Clipboard::new()
        .and_then(|mut cb| cb.set_text(text))
        .map_err(|e| format!("clipboard: {e}"))
}

fn on_hotkey(app: &AppHandle, pressed: bool) {
    let now = Instant::now();
    let action = {
        let st = app.state::<Shared>();
        let mut p = st.press.lock().unwrap();
        if pressed { p.on_press(now) } else { p.on_release(now) }
    };
    run_action(app, action);
}

fn on_key_event(app: &AppHandle, ev: keyhook::KeyEvent) {
    match ev {
        keyhook::KeyEvent::Pressed => on_hotkey(app, true),
        keyhook::KeyEvent::Released => on_hotkey(app, false),
        keyhook::KeyEvent::Interrupted => {
            let action = app.state::<Shared>().press.lock().unwrap().on_interrupt();
            run_action(app, action);
        }
    }
}

/// Install the keyboard hook once; the key it watches comes from the settings and can change.
fn start_key_hook(app: &AppHandle, key: &str) -> Result<(), String> {
    let combo = keyhook::parse_key(key)?;
    let (tx, rx) = std::sync::mpsc::channel();
    keyhook::install(combo, tx)?;
    let app = app.clone();
    std::thread::Builder::new()
        .name("dictation-key-events".into())
        .spawn(move || {
            for ev in rx {
                on_key_event(&app, ev);
            }
        })
        .map_err(|e| e.to_string())?;
    Ok(())
}

fn register_shortcut(app: &AppHandle, shortcut: &str) -> Result<(), String> {
    let gs = app.global_shortcut();
    gs.unregister_all().map_err(|e| e.to_string())?;
    if shortcut.trim().is_empty() {
        return Ok(());
    }
    gs.register(shortcut.trim()).map_err(|e| format!("shortcut '{shortcut}': {e}"))
}

fn autostart_enabled(app: &AppHandle) -> bool {
    use tauri_plugin_autostart::ManagerExt;
    if packaged::is_packaged() {
        return packaged::startup_enabled();
    }
    app.autolaunch().is_enabled().unwrap_or(false)
}

fn set_autostart(app: &AppHandle, on: bool) -> Result<(), String> {
    use tauri_plugin_autostart::ManagerExt;
    if packaged::is_packaged() {
        return packaged::set_startup(on);
    }
    let m = app.autolaunch();
    if on { m.enable() } else { m.disable() }.map_err(|e| format!("start with Windows: {e}"))
}

fn show_window(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

/// Open the window on one of its tabs ("dictation", "history" or "settings").
fn show_tab(app: &AppHandle, tab: &str) {
    show_window(app);
    let _ = app.emit("show-tab", tab);
}

#[tauri::command]
fn get_settings(app: AppHandle) -> Value {
    let st = app.state::<Shared>();
    let s = st.settings.lock().unwrap().clone();
    let dir = st.data_dir.clone();
    json!({
        "settings": s,
        "label": s.label(),
        "words": settings::read_words(&dir),
        "keys": keyhook::CHOICES.iter().map(|(id, label)| json!({"id": id, "label": label})).collect::<Vec<_>>(),
        "styles": settings::STYLES.iter().map(|(id, label)| json!({"id": id, "label": label})).collect::<Vec<_>>(),
        "settings_file": st.settings_path.display().to_string(),
        "words_file": settings::words_path(&dir).display().to_string(),
        "key_available": st.hook_installed.load(Ordering::SeqCst),
        "autostart": autostart_enabled(&app),
        "installed": !cfg!(debug_assertions),
        "api_keys": api_key_status(),
    })
}

/// Apply and save. Returns the new "hold ..." label.
#[tauri::command]
async fn save_settings(app: AppHandle, settings: Settings, words: String, autostart: bool) -> Result<String, String> {
    let new = Settings {
        key: settings.key.trim().to_string(),
        shortcut: settings.shortcut.trim().to_lowercase(),
        style: settings.style,
    };
    new.validate()?;
    let st = app.state::<Shared>();
    if st.recorder.lock().unwrap().is_some() {
        return Err("finish the current dictation first".into());
    }
    let old = st.settings.lock().unwrap().clone();
    let dir = st.data_dir.clone();

    if new.shortcut != old.shortcut {
        if let Err(e) = register_shortcut(&app, &new.shortcut) {
            let _ = register_shortcut(&app, &old.shortcut); // put the old one back
            return Err(e);
        }
    }
    if new.key != old.key {
        if !keyhook::set_key(keyhook::parse_key(&new.key)?) && new.key != "off" {
            return Err("the keyboard hook is not running, so only the shortcut can be used".into());
        }
    }
    if autostart != autostart_enabled(&app) {
        set_autostart(&app, autostart)?;
    }
    let words_changed = !settings::same_words(&settings::read_words(&dir), &words);
    if words_changed {
        settings::write_words(&dir, &words)?;
    }
    settings::save(&st.settings_path, &new)?;
    st.press.lock().unwrap().reset();
    *st.settings.lock().unwrap() = new.clone();

    // The engine reads the style and the word list when it starts: restart it now, so the
    // next dictation does not wait for it.
    if words_changed || new.style != old.style {
        let mut sc = st.sidecar.lock().unwrap();
        sc.set_args(engine_args(&st, &new));
        sc.shutdown();
        drop(sc);
        status(&app, "working", "restarting the engine");
        if let Err(e) = engine_sender(&app) {
            status(&app, "error", &e);
        }
    } else {
        status(&app, "idle", "settings saved");
    }
    Ok(new.label())
}

fn main() {
    tauri::Builder::default()
        // Must be the first plugin: a second copy would install a second keyboard hook and
        // paste every dictation twice. Starting it again just shows the running one.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| show_window(app)))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec!["--minimized"]),
        ))
        .invoke_handler(tauri::generate_handler![get_settings, save_settings, bar_action, get_history, clear_history, undo_clear_history, delete_history_entry, restore_history_entry, copy_text, save_api_key, remove_api_key])
        .setup(move |app| {
            let handle = app.handle().clone();

            let settings_path = app.path().app_config_dir()?.join("settings.json");
            let first_run = !settings_path.exists();
            let (s, warning) = settings::load(&settings_path);
            if let Some(w) = &warning {
                eprintln!("{w}");
            }
            // The installed app starts with Windows from its first run (turn it off in
            // Settings). Development builds never register themselves, and neither does the
            // Store package: there the user turns it on in Settings (Store policy).
            if first_run && !cfg!(debug_assertions) && !packaged::is_packaged() {
                if let Err(e) = set_autostart(&handle, true).and_then(|_| settings::save(&settings_path, &s)) {
                    eprintln!("{e}");
                }
            }
            // The window starts hidden (tauri.conf.json). Show it, unless Windows started the
            // app at sign-in: then it stays in the tray.
            let at_sign_in = std::env::args().any(|a| a == "--minimized") || packaged::launched_at_startup();
            if !at_sign_in {
                show_window(&handle);
            }

            // Shortcut handler: pressed starts, released stops (see press.rs for tap = hands-free).
            app.handle().plugin(
                tauri_plugin_global_shortcut::Builder::new()
                    .with_handler(|app, _shortcut, event| {
                        on_hotkey(app, event.state == ShortcutState::Pressed);
                    })
                    .build(),
            )?;

            // State first: the key hook and the shortcut call into it as soon as they exist.
            let data_dir = app.path().app_data_dir()?;
            let history_path = data_dir.join("history.jsonl");
            if let Err(e) = settings::ensure_words(&data_dir, &engine_dir()) {
                eprintln!("word list: {e}");
            }
            app.manage(Shared {
                sidecar: Mutex::new(Sidecar::new()),
                recorder: Mutex::new(None),
                press: Mutex::new(PressLogic::new(Duration::from_millis(250))),
                settings: Mutex::new(s.clone()),
                settings_path,
                history_path,
                data_dir: data_dir.clone(),
                hook_installed: AtomicBool::new(false),
                clock: Mutex::new(None),
                in_flight: AtomicBool::new(false),
                last_interim: Mutex::new(String::new()),
                bar_gen: AtomicU64::new(0),
            });
            {
                let st = handle.state::<Shared>();
                let args = engine_args(&st, &s);
                st.sidecar.lock().unwrap().set_args(args);
            }
            // The floating bar: clicking it must not take focus from the app being typed in.
            #[cfg(windows)]
            {
                if let Some(Ok(h)) = handle.get_webview_window("bar").map(|w| w.hwnd()) {
                    overlay::make_no_activate(h.0 as isize);
                }
            }
            // Hidden until a dictation starts.
            bar_hide(&handle);
            match start_key_hook(&handle, &s.key) {
                Ok(()) => handle.state::<Shared>().hook_installed.store(true, Ordering::SeqCst),
                Err(e) => eprintln!("dictation key unavailable: {e}"),
            }
            if let Err(e) = register_shortcut(&handle, &s.shortcut) {
                eprintln!("{e}");
            }

            // Tray: the app lives here; closing the window only hides it. A left click opens
            // History; a right click shows the menu.
            let history = MenuItem::with_id(app, "history", "History", true, None::<&str>)?;
            let settings = MenuItem::with_id(app, "settings", "Settings", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&history, &settings, &quit])?;
            let mut tray = TrayIconBuilder::new().menu(&menu).show_menu_on_left_click(false).tooltip("Dictate");
            if let Some(icon) = app.default_window_icon() {
                tray = tray.icon(icon.clone());
            }
            tray.on_tray_icon_event(|tray, event| {
                if let TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } = event {
                    show_tab(tray.app_handle(), "history");
                }
            })
            .on_menu_event(|app, event| match event.id().as_ref() {
                "history" => show_tab(app, "history"),
                "settings" => show_tab(app, "settings"),
                "quit" => {
                    app.state::<Shared>().sidecar.lock().unwrap().shutdown();
                    app.exit(0);
                }
                _ => {}
            })
            .build(app)?;

            // Start the engine now so the first dictation does not wait for Python to load.
            if let Err(e) = engine_sender(&handle) {
                status(&handle, "error", &e);
            }
            if let Some(w) = warning {
                status(&handle, "error", &w);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running the app");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bar_sits_bottom_centre_above_the_taskbar() {
        // 1920 x 1080 screen at 100 %
        let (x, y, w, h) = bar_rect(0, 0, 1920, 1080, 1.0);
        assert_eq!((w, h), (600, 96));
        assert_eq!(x, (1920 - 600) / 2);
        assert_eq!(y, 1080 - 96 - 56);
        // a second screen to the right, at 150 %: stays on that screen, scaled
        let (x, y, w, _) = bar_rect(1920, 0, 2880, 1620, 1.5);
        assert_eq!(w, 900);
        assert!(x >= 1920 && x + w as i32 <= 1920 + 2880);
        assert!(y + 144 <= 1620);
    }

    #[test]
    fn clock_leaves_out_paused_time() {
        let mut c = Clock::new();
        c.started -= Duration::from_secs(10);
        c.set_paused(true);
        c.paused_at = Some(Instant::now() - Duration::from_secs(4));
        assert_eq!(c.elapsed().as_secs(), 6);
        c.set_paused(false);
        assert_eq!(c.elapsed().as_secs(), 6);
    }
}
