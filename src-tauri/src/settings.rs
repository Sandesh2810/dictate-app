//! The user's settings: kept in settings.json in the app's config folder, changed from the
//! Settings panel. The word list is the engine's own my_words.txt, edited in place.

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::keyhook;

pub const STYLES: &[(&str, &str)] = &[
    ("grammar", "Clean up and fix grammar (Claude)"),
    ("light", "Clean up only: punctuation, fillers, corrections (Claude)"),
    ("rules", "No AI: remove fillers and add a full stop (offline, instant)"),
];

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(default)]
pub struct Settings {
    /// Key or modifier combination to hold, from keyhook::CHOICES ("off" for none).
    pub key: String,
    /// Regular shortcut such as "ctrl+shift+space"; empty for none.
    pub shortcut: String,
    /// Cleanup style, from STYLES.
    pub style: String,
}

impl Default for Settings {
    fn default() -> Self {
        Self {
            key: std::env::var("DICTATE_KEY").unwrap_or_else(|_| "ctrlalt".into()),
            shortcut: std::env::var("DICTATE_HOTKEY").unwrap_or_else(|_| "ctrl+shift+space".into()),
            style: "grammar".into(),
        }
    }
}

impl Settings {
    /// Checks everything except the shortcut, which only the OS can judge (it is tried
    /// when it is registered).
    pub fn validate(&self) -> Result<(), String> {
        let key = keyhook::parse_key(&self.key)?;
        if !STYLES.iter().any(|s| s.0 == self.style) {
            return Err(format!("unknown cleanup style '{}'", self.style));
        }
        if key.is_none() && self.shortcut.trim().is_empty() {
            return Err("choose a dictation key or a shortcut, or you will have no way to dictate".into());
        }
        Ok(())
    }

    /// Arguments for `python -m dictation_engine serve`.
    pub fn engine_args(&self) -> Vec<String> {
        match self.style.as_str() {
            "rules" => vec!["--cleanup".into(), "rules".into()],
            s => vec!["--style".into(), s.into()],
        }
    }

    /// "Ctrl + Alt or Ctrl+Shift+Space", for the window.
    pub fn label(&self) -> String {
        let mut parts = Vec::new();
        if let Ok(Some(c)) = keyhook::parse_key(&self.key) {
            parts.push(c.label.to_string());
        }
        if !self.shortcut.trim().is_empty() {
            parts.push(pretty(&self.shortcut));
        }
        if parts.is_empty() { "nothing (open Settings)".into() } else { parts.join(" or ") }
    }
}

pub fn pretty(hotkey: &str) -> String {
    hotkey
        .split('+')
        .map(|p| {
            let p = p.trim();
            let mut c = p.chars();
            c.next().map(|f| f.to_uppercase().collect::<String>() + c.as_str()).unwrap_or_default()
        })
        .collect::<Vec<_>>()
        .join("+")
}

/// Load settings; a missing file gives the defaults, a damaged one the defaults plus a warning.
pub fn load(path: &Path) -> (Settings, Option<String>) {
    match std::fs::read_to_string(path) {
        Err(_) => (Settings::default(), None),
        Ok(text) => match serde_json::from_str::<Settings>(&text) {
            Ok(s) if s.validate().is_ok() => (s, None),
            Ok(_) | Err(_) => (
                Settings::default(),
                Some(format!("{} could not be used; default settings loaded", path.display())),
            ),
        },
    }
}

/// Write via a temporary file so a crash never leaves a half-written settings file.
pub fn save(path: &Path, s: &Settings) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let tmp = path.with_extension("json.tmp");
    let text = serde_json::to_string_pretty(s).map_err(|e| e.to_string())?;
    std::fs::write(&tmp, text).map_err(|e| e.to_string())?;
    std::fs::rename(&tmp, path).map_err(|e| e.to_string())
}

/// The word list lives in the app's data folder (the program folder is read-only once
/// installed from the Store). `dir` is that folder.
pub fn words_path(dir: &Path) -> PathBuf {
    dir.join("my_words.txt")
}

pub fn read_words(dir: &Path) -> String {
    std::fs::read_to_string(words_path(dir)).unwrap_or_default()
}

/// Save the word list with Windows line endings and a final newline.
pub fn write_words(dir: &Path, text: &str) -> Result<(), String> {
    let body: Vec<&str> = text.lines().map(|l| l.trim_end()).collect();
    let mut out = body.join("\r\n").trim_end().to_string();
    out.push_str("\r\n");
    std::fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    std::fs::write(words_path(dir), out).map_err(|e| e.to_string())
}

/// First run: make sure the word list exists in `data_dir`, bringing over an older list
/// kept beside the engine (development setups) if there is one.
pub fn ensure_words(data_dir: &Path, engine_dir: &Path) -> Result<(), String> {
    if words_path(data_dir).exists() {
        return Ok(());
    }
    let old = read_words(engine_dir);
    let text = if old.trim().is_empty() {
        "# Names, products and spellings Dictate should get right, one per line.\n".to_string()
    } else {
        old
    };
    write_words(data_dir, &text)
}

/// Same list after normalising, so saving an unchanged list does not restart the engine.
pub fn same_words(a: &str, b: &str) -> bool {
    let norm = |t: &str| t.lines().map(|l| l.trim_end().to_string()).filter(|l| !l.is_empty()).collect::<Vec<_>>();
    norm(a) == norm(b)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn s(key: &str, shortcut: &str, style: &str) -> Settings {
        Settings { key: key.into(), shortcut: shortcut.into(), style: style.into() }
    }

    #[test]
    fn word_list_moves_to_the_data_folder_once() {
        let root = std::env::temp_dir().join(format!("dictate-words-move-{}", std::process::id()));
        let (data, engine) = (root.join("data"), root.join("engine"));
        std::fs::create_dir_all(&engine).unwrap();
        std::fs::write(words_path(&engine), "Deepgram\r\nAnthropic\r\n").unwrap();
        ensure_words(&data, &engine).unwrap();
        assert!(same_words(&read_words(&data), "Deepgram\nAnthropic"));
        write_words(&data, "Deepgram").unwrap();
        ensure_words(&data, &engine).unwrap(); // already there: left alone
        assert!(same_words(&read_words(&data), "Deepgram"));
        let fresh = root.join("fresh");
        ensure_words(&fresh, &root.join("nowhere")).unwrap();
        assert!(read_words(&fresh).starts_with('#'));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn validation() {
        assert!(s("ctrlalt", "ctrl+shift+space", "grammar").validate().is_ok());
        assert!(s("off", "alt+space", "light").validate().is_ok());
        assert!(s("ctrlalt", "", "rules").validate().is_ok());
        assert!(s("off", " ", "grammar").validate().is_err()); // no way to dictate
        assert!(s("banana", "", "grammar").validate().is_err());
        assert!(s("ctrlalt", "", "poetry").validate().is_err());
    }

    #[test]
    fn engine_args_and_label() {
        assert_eq!(s("ctrlalt", "", "grammar").engine_args(), ["--style", "grammar"]);
        assert_eq!(s("ctrlalt", "", "rules").engine_args(), ["--cleanup", "rules"]);
        assert_eq!(s("ctrlalt", "ctrl+shift+space", "light").label(), "Ctrl + Alt or Ctrl+Shift+Space");
        assert_eq!(s("off", "alt+space", "light").label(), "Alt+Space");
    }

    #[test]
    fn save_load_round_trip_and_damaged_file() {
        let dir = std::env::temp_dir().join(format!("dictate-settings-test-{}", std::process::id()));
        let path = dir.join("settings.json");
        let want = s("rctrl", "", "light");
        save(&path, &want).unwrap();
        assert_eq!(load(&path), (want, None));
        std::fs::write(&path, "{ not json").unwrap();
        let (got, warning) = load(&path);
        assert_eq!(got, Settings::default());
        assert!(warning.is_some());
        // missing fields fall back to defaults, unknown values are rejected
        std::fs::write(&path, r#"{"style": "light"}"#).unwrap();
        assert_eq!(load(&path).0.style, "light");
        std::fs::write(&path, r#"{"key": "banana"}"#).unwrap();
        assert!(load(&path).1.is_some());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn word_list_file() {
        let dir = std::env::temp_dir().join(format!("dictate-words-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        write_words(&dir, "# mine\nDeepgram  \nGitHub Actions\n\n\n").unwrap();
        assert_eq!(std::fs::read_to_string(words_path(&dir)).unwrap(), "# mine\r\nDeepgram\r\nGitHub Actions\r\n");
        assert!(same_words(&read_words(&dir), "# mine\nDeepgram\n\nGitHub Actions"));
        assert!(!same_words(&read_words(&dir), "# mine\nDeepgram"));
        let _ = std::fs::remove_dir_all(&dir);
    }
}
