//! Put text into whatever app has focus: save the clipboard, set our text, send Ctrl+V,
//! then put the user's clipboard back.
//!
//! Known limits (Windows): an app running as administrator ignores input from a normal
//! process (UIPI), so the paste does nothing there; and only *text* clipboard contents
//! are restored (an image on the clipboard is lost). Both are on the roadmap.

use std::thread::sleep;
use std::time::Duration;

use enigo::{
    Direction::{Click, Press, Release},
    Enigo, Key, Keyboard, Settings,
};

pub fn paste(text: &str) -> Result<(), String> {
    let mut cb = arboard::Clipboard::new().map_err(|e| format!("clipboard: {e}"))?;
    let previous = cb.get_text().ok();
    cb.set_text(text.to_string()).map_err(|e| format!("clipboard: {e}"))?;
    sleep(Duration::from_millis(40)); // let the clipboard owner change settle

    let mut enigo = Enigo::new(&Settings::default()).map_err(|e| format!("keyboard: {e}"))?;
    let sent = enigo
        .key(Key::Control, Press)
        .and_then(|_| enigo.key(Key::Unicode('v'), Click))
        .and_then(|_| enigo.key(Key::Control, Release));
    // give the target app time to read the clipboard before we restore it
    sleep(Duration::from_millis(300));
    if let Some(p) = previous {
        let _ = cb.set_text(p);
    }
    sent.map_err(|e| format!("sending Ctrl+V: {e}"))
}
