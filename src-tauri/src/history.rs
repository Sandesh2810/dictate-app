//! Dictation history: a JSON-lines file the engine appends to after every dictation,
//! *before* the app pastes it (see wispr-eval/dictation_engine/history.py). The app only
//! appends itself when the engine died mid-dictation and only the live transcript is left.

use std::io::Write;
use std::path::Path;

use serde_json::Value;

/// Newest first, at most `limit` entries. Lines that do not parse (a half-written last line
/// after a power cut) are skipped.
pub fn read(path: &Path, limit: usize) -> Vec<Value> {
    let Ok(text) = std::fs::read_to_string(path) else { return Vec::new() };
    text.lines()
        .rev()
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .filter(|v| v.is_object())
        .take(limit)
        .collect()
}

pub fn append(path: &Path, record: &Value) -> Result<(), String> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir).map_err(|e| format!("history folder: {e}"))?;
    }
    let mut f = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .map_err(|e| format!("history: {e}"))?;
    let mut line = record.to_string();
    line.push('\n');
    if !ends_with_newline(path) {
        line.insert(0, '\n'); // a torn last line must not swallow this record
    }
    f.write_all(line.as_bytes()).and_then(|_| f.sync_all()).map_err(|e| format!("history: {e}"))
}

fn backup_of(path: &Path) -> std::path::PathBuf {
    path.with_extension("cleared.jsonl")
}

fn count(path: &Path) -> usize {
    read(path, usize::MAX).len()
}

/// Empty the history. The old entries are kept in one backup file until the next clear, so
/// the History tab can offer Undo. Returns how many entries were cleared.
pub fn clear(path: &Path) -> Result<usize, String> {
    let n = count(path);
    if !path.exists() {
        return Ok(0);
    }
    let backup = backup_of(path);
    let _ = std::fs::remove_file(&backup);
    std::fs::rename(path, &backup).map_err(|e| format!("could not clear the history: {e}"))?;
    Ok(n)
}

/// Put the cleared entries back, before anything dictated since. Returns the new total.
pub fn undo_clear(path: &Path) -> Result<usize, String> {
    let backup = backup_of(path);
    let old = std::fs::read_to_string(&backup).map_err(|_| "there is nothing to undo".to_string())?;
    let newer = std::fs::read_to_string(path).unwrap_or_default();
    let mut all = old;
    if !all.is_empty() && !all.ends_with('\n') {
        all.push('\n');
    }
    all.push_str(&newer);
    let tmp = path.with_extension("restore.tmp");
    std::fs::write(&tmp, all).map_err(|e| format!("history: {e}"))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("history: {e}"))?;
    let _ = std::fs::remove_file(&backup);
    Ok(count(path))
}

/// True for a missing or empty file too.
fn ends_with_newline(path: &Path) -> bool {
    use std::io::{Read, Seek, SeekFrom};
    let Ok(mut f) = std::fs::File::open(path) else { return true };
    if f.seek(SeekFrom::End(-1)).is_err() {
        return true; // empty
    }
    let mut b = [0u8; 1];
    f.read_exact(&mut b).map(|_| b[0] == b'\n').unwrap_or(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn newest_first_and_torn_lines_skipped() {
        let p = std::env::temp_dir().join(format!("dictate-history-{}.jsonl", std::process::id()));
        let _ = std::fs::remove_file(&p);
        assert!(read(&p, 10).is_empty(), "no file yet");
        append(&p, &json!({"text": "first"})).unwrap();
        append(&p, &json!({"text": "second"})).unwrap();
        std::fs::OpenOptions::new().append(true).open(&p).unwrap().write_all(b"{\"text\": \"half").unwrap();
        let rows = read(&p, 10);
        assert_eq!(rows.iter().map(|r| r["text"].as_str().unwrap()).collect::<Vec<_>>(), ["second", "first"]);
        assert_eq!(read(&p, 1).len(), 1);
        append(&p, &json!({"text": "after the cut"})).unwrap();
        assert_eq!(read(&p, 1)[0]["text"], "after the cut");
        let _ = std::fs::remove_file(&p);
    }

    #[test]
    fn clear_then_undo_keeps_newer_dictations() {
        let p = std::env::temp_dir().join(format!("dictate-history-clear-{}.jsonl", std::process::id()));
        let _ = std::fs::remove_file(&p);
        let _ = std::fs::remove_file(backup_of(&p));
        assert_eq!(clear(&p).unwrap(), 0, "nothing to clear");
        assert!(undo_clear(&p).is_err(), "nothing to undo");
        append(&p, &json!({"text": "one"})).unwrap();
        append(&p, &json!({"text": "two"})).unwrap();
        assert_eq!(clear(&p).unwrap(), 2);
        assert!(read(&p, 10).is_empty());
        append(&p, &json!({"text": "three"})).unwrap(); // dictated after clearing
        assert_eq!(undo_clear(&p).unwrap(), 3);
        let texts: Vec<_> = read(&p, 10).iter().map(|r| r["text"].as_str().unwrap().to_string()).collect();
        assert_eq!(texts, ["three", "two", "one"]);
        assert!(undo_clear(&p).is_err(), "undo works once");
        let _ = std::fs::remove_file(&p);
    }
}
