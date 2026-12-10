//! Hold-to-talk on a key or a modifier combination (Ctrl+Alt by default), which a normal
//! global shortcut cannot register. A low-level keyboard hook sees every key on the desktop.
//!
//! * Keys are never swallowed: Ctrl+Alt+T or Right Ctrl + C still reach your apps.
//! * If any other key is pressed while the dictation keys are held, it was a shortcut, not a
//!   dictation, so the dictation is cancelled (`KeyEvent::Interrupted`).
//! * Keys the app types itself (the Ctrl+V paste) are marked "injected" and ignored.
//! * The dictation key can be changed while the app runs (`set_key`).
//! * The hook callback only forwards events to a channel: Windows drops hooks that are slow.

use std::sync::mpsc::Sender;

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum KeyEvent {
    Pressed,
    Released,
    Interrupted,
}

const CTRL: &[u32] = &[0xA2, 0xA3, 0x11]; // left, right, generic
const ALT: &[u32] = &[0xA4, 0xA5, 0x12];
const WIN: &[u32] = &[0x5B, 0x5C];

/// What to hold: every group must have at least one of its keys down.
#[derive(Debug, PartialEq, Eq, Clone)]
pub struct Combo {
    pub id: &'static str,
    pub label: &'static str,
    groups: Vec<&'static [u32]>,
}

/// (id, label) of every choice, for the settings screen. The first is the default.
pub const CHOICES: &[(&str, &str)] = &[
    ("ctrlalt", "Ctrl + Alt"),
    ("ctrlwin", "Ctrl + Win"),
    ("rctrl", "Right Ctrl"),
    ("ralt", "Right Alt"),
    ("rshift", "Right Shift"),
    ("scrolllock", "Scroll Lock"),
    ("pause", "Pause"),
    ("f13", "F13"),
    ("off", "Off (use the shortcut only)"),
];

pub fn parse_key(name: &str) -> Result<Option<Combo>, String> {
    let n = name.trim().to_ascii_lowercase().replace(['_', '-', ' ', '+'], "");
    let n = match n.as_str() {
        "" | "none" => "off",
        "altctrl" => "ctrlalt",
        "winctrl" => "ctrlwin",
        "rightctrl" | "rcontrol" => "rctrl",
        "rightalt" | "altgr" => "ralt",
        "rightshift" => "rshift",
        other => other,
    };
    let groups: Vec<&'static [u32]> = match n {
        "off" => return Ok(None),
        "ctrlalt" => vec![CTRL, ALT],
        "ctrlwin" => vec![CTRL, WIN],
        "rctrl" => vec![&[0xA3]],
        "ralt" => vec![&[0xA5]],
        "rshift" => vec![&[0xA1]],
        "scrolllock" => vec![&[0x91]],
        "pause" => vec![&[0x13]],
        "f13" => vec![&[0x7C]],
        _ => {
            let ids: Vec<&str> = CHOICES.iter().map(|c| c.0).collect();
            return Err(format!("unknown dictation key '{name}' (choose: {})", ids.join(", ")));
        }
    };
    let (id, label) = *CHOICES.iter().find(|c| c.0 == n).expect("every key is in CHOICES");
    Ok(Some(Combo { id, label, groups }))
}

/// Turns raw key events into dictation events. No OS calls, so it is unit-tested.
pub struct KeyFilter {
    combo: Option<Combo>,
    down: Vec<u32>, // combo keys currently held
    active: bool,
    interrupted: bool,
}

impl KeyFilter {
    pub fn new(combo: Option<Combo>) -> Self {
        Self { combo, down: Vec::new(), active: false, interrupted: false }
    }

    pub fn set_combo(&mut self, combo: Option<Combo>) {
        *self = Self::new(combo);
    }

    fn all_held(&self, combo: &Combo) -> bool {
        combo.groups.iter().all(|g| g.iter().any(|k| self.down.contains(k)))
    }

    pub fn on_key(&mut self, vk: u32, down: bool, injected: bool) -> Option<KeyEvent> {
        if injected {
            return None;
        }
        let Some(combo) = self.combo.clone() else { return None };
        let in_combo = combo.groups.iter().any(|g| g.contains(&vk));
        if in_combo {
            if down {
                if self.down.contains(&vk) {
                    return None; // auto-repeat
                }
                self.down.push(vk);
                if !self.active && self.all_held(&combo) {
                    self.active = true;
                    self.interrupted = false;
                    return Some(KeyEvent::Pressed);
                }
                return None;
            }
            self.down.retain(|k| *k != vk);
            if self.active && !self.all_held(&combo) {
                self.active = false;
                if self.interrupted {
                    self.interrupted = false;
                    return None; // the cancel was already sent
                }
                return Some(KeyEvent::Released);
            }
            return None;
        }
        if down && self.active && !self.interrupted {
            self.interrupted = true;
            return Some(KeyEvent::Interrupted);
        }
        None
    }
}

#[cfg(windows)]
mod win {
    use super::{Combo, KeyEvent, KeyFilter};
    use std::sync::mpsc::Sender;
    use std::sync::{Mutex, OnceLock};
    use windows_sys::Win32::Foundation::{LPARAM, LRESULT, WPARAM};
    use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        CallNextHookEx, GetMessageW, SetWindowsHookExW, HC_ACTION, KBDLLHOOKSTRUCT, LLKHF_INJECTED,
        MSG, WH_KEYBOARD_LL, WM_KEYDOWN, WM_KEYUP, WM_SYSKEYDOWN, WM_SYSKEYUP,
    };

    struct HookState {
        filter: KeyFilter,
        tx: Sender<KeyEvent>,
    }

    static STATE: OnceLock<Mutex<HookState>> = OnceLock::new();

    unsafe extern "system" fn hook_proc(code: i32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        if code == HC_ACTION as i32 {
            let msg = wparam as u32;
            let down = msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN;
            let up = msg == WM_KEYUP || msg == WM_SYSKEYUP;
            if down || up {
                // SAFETY: for WH_KEYBOARD_LL with HC_ACTION, lparam points to a KBDLLHOOKSTRUCT.
                let kb = unsafe { &*(lparam as *const KBDLLHOOKSTRUCT) };
                let injected = kb.flags & LLKHF_INJECTED != 0;
                if let Some(st) = STATE.get() {
                    if let Ok(mut st) = st.try_lock() {
                        if let Some(ev) = st.filter.on_key(kb.vkCode, down, injected) {
                            let _ = st.tx.send(ev);
                        }
                    }
                }
            }
        }
        unsafe { CallNextHookEx(std::ptr::null_mut(), code, wparam, lparam) }
    }

    pub fn set_key(combo: Option<Combo>) -> bool {
        match STATE.get() {
            Some(st) => {
                st.lock().unwrap().filter.set_combo(combo);
                true
            }
            None => false,
        }
    }

    pub fn install(combo: Option<Combo>, tx: Sender<KeyEvent>) -> Result<(), String> {
        if STATE.set(Mutex::new(HookState { filter: KeyFilter::new(combo), tx })).is_err() {
            return Err("keyboard hook already installed".into());
        }
        let (ready_tx, ready_rx) = std::sync::mpsc::channel();
        std::thread::Builder::new()
            .name("dictation-key-hook".into())
            .spawn(move || unsafe {
                let hook = SetWindowsHookExW(
                    WH_KEYBOARD_LL,
                    Some(hook_proc),
                    GetModuleHandleW(std::ptr::null()),
                    0,
                );
                if hook.is_null() {
                    let _ = ready_tx.send(Err("could not install the keyboard hook".to_string()));
                    return;
                }
                let _ = ready_tx.send(Ok(()));
                // The hook runs on this thread, so it must keep pumping messages.
                let mut msg: MSG = std::mem::zeroed();
                while GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) > 0 {}
            })
            .map_err(|e| e.to_string())?;
        ready_rx.recv().map_err(|e| e.to_string())?
    }
}

/// Install the hook once, at startup. `combo` may be None (off) and changed later.
#[cfg(windows)]
pub fn install(combo: Option<Combo>, tx: Sender<KeyEvent>) -> Result<(), String> {
    win::install(combo, tx)
}

/// Change the dictation key. False if the hook is not installed.
#[cfg(windows)]
pub fn set_key(combo: Option<Combo>) -> bool {
    win::set_key(combo)
}

#[cfg(not(windows))]
pub fn install(_combo: Option<Combo>, _tx: Sender<KeyEvent>) -> Result<(), String> {
    Err("single-key dictation is only implemented on Windows".into())
}

#[cfg(not(windows))]
pub fn set_key(_combo: Option<Combo>) -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;
    const LCTRL: u32 = 0xA2;
    const RCTRL: u32 = 0xA3;
    const LALT: u32 = 0xA4;
    const RALT: u32 = 0xA5;
    const C: u32 = 0x43;
    const T: u32 = 0x54;

    fn filter(name: &str) -> KeyFilter {
        KeyFilter::new(parse_key(name).unwrap())
    }

    #[test]
    fn single_key_hold_and_release() {
        let mut f = filter("rctrl");
        assert_eq!(f.on_key(RCTRL, true, false), Some(KeyEvent::Pressed));
        assert_eq!(f.on_key(RCTRL, true, false), None); // auto-repeat
        assert_eq!(f.on_key(RCTRL, false, false), Some(KeyEvent::Released));
    }

    #[test]
    fn ctrl_alt_either_order_either_side() {
        let mut f = filter("ctrlalt");
        assert_eq!(f.on_key(LCTRL, true, false), None); // Ctrl alone does nothing
        assert_eq!(f.on_key(LCTRL, true, false), None);
        assert_eq!(f.on_key(LALT, true, false), Some(KeyEvent::Pressed));
        assert_eq!(f.on_key(LALT, true, false), None); // auto-repeat
        assert_eq!(f.on_key(LALT, false, false), Some(KeyEvent::Released)); // first key up ends it
        assert_eq!(f.on_key(LCTRL, false, false), None);
        // Alt first, right-hand keys
        assert_eq!(f.on_key(RALT, true, false), None);
        assert_eq!(f.on_key(RCTRL, true, false), Some(KeyEvent::Pressed));
        assert_eq!(f.on_key(RCTRL, false, false), Some(KeyEvent::Released));
        assert_eq!(f.on_key(RALT, false, false), None);
    }

    #[test]
    fn ctrl_alt_shortcut_cancels_once() {
        let mut f = filter("ctrlalt");
        f.on_key(LCTRL, true, false);
        f.on_key(LALT, true, false);
        assert_eq!(f.on_key(T, true, false), Some(KeyEvent::Interrupted)); // Ctrl+Alt+T
        assert_eq!(f.on_key(T, false, false), None);
        assert_eq!(f.on_key(C, true, false), None);
        assert_eq!(f.on_key(LALT, false, false), None);
        assert_eq!(f.on_key(LCTRL, false, false), None);
        f.on_key(LCTRL, true, false);
        assert_eq!(f.on_key(LALT, true, false), Some(KeyEvent::Pressed)); // next hold is clean
    }

    #[test]
    fn plain_ctrl_shortcuts_never_start() {
        let mut f = filter("ctrlalt");
        f.on_key(LCTRL, true, false);
        assert_eq!(f.on_key(C, true, false), None); // Ctrl+C
        assert_eq!(f.on_key(C, false, false), None);
        assert_eq!(f.on_key(LCTRL, false, false), None);
    }

    #[test]
    fn injected_keys_are_ignored() {
        let mut f = filter("ctrlalt");
        f.on_key(LCTRL, true, false);
        f.on_key(LALT, true, false);
        assert_eq!(f.on_key(LCTRL, true, true), None); // our own Ctrl+V
        assert_eq!(f.on_key(0x56, true, true), None);
        assert_eq!(f.on_key(LALT, false, false), Some(KeyEvent::Released));
    }

    #[test]
    fn changing_or_turning_off_the_key() {
        let mut f = filter("ctrlalt");
        f.on_key(LCTRL, true, false);
        f.set_combo(parse_key("rctrl").unwrap());
        assert_eq!(f.on_key(LALT, true, false), None);
        assert_eq!(f.on_key(RCTRL, true, false), Some(KeyEvent::Pressed));
        f.set_combo(None);
        assert_eq!(f.on_key(RCTRL, false, false), None);
        assert_eq!(f.on_key(RCTRL, true, false), None);
    }

    #[test]
    fn key_names() {
        assert_eq!(parse_key("Ctrl+Alt").unwrap().unwrap().id, "ctrlalt");
        assert_eq!(parse_key("alt + ctrl").unwrap().unwrap().label, "Ctrl + Alt");
        assert_eq!(parse_key("Right-Ctrl").unwrap().unwrap().id, "rctrl");
        assert_eq!(parse_key("off").unwrap(), None);
        assert!(parse_key("banana").is_err());
        for (id, _) in CHOICES {
            assert!(parse_key(id).is_ok(), "{id}");
        }
    }
}
