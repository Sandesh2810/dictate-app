//! Dictation history: a JSON-lines file the engine appends to after every dictation,
//! *before* the app pastes it (see wispr-eval/dictation_engine/history.py). The app only
//! appends itself when the engine died mid-dictation and only the live transcript is left.

use std::io::Write;
use std::path::Path;

use serde_json::Value;

/// Newest first, at most `limit` entries. Lines that do not parse (a half-written last line
/// after a power cut) are skipped. Each entry gets `_line`, its line number in the file,
/// which `delete` uses to find it again.
pub fn read(path: &Path, limit: usize) -> Vec<Value> {
    let Ok(text) = std::fs::read_to_string(path) else { return Vec::new() };
    let lines: Vec<&str> = text.lines().collect();
    lines
        .into_iter()
        .enumerate()
        .rev()
        .filter_map(|(i, l)| {
            let mut v = serde_json::from_str::<Value>(l).ok().filter(|v| v.is_object())?;
            v["_line"] = Value::from(i);
            Some(v)
        })
        .take(limit)
        .collect()
}

fn without_line(v: &Value) -> Value {
    let mut v = v.clone();
    if let Some(o) = v.as_object_mut() {
        o.remove("_line");
    }
    v
}

fn write_lines(path: &Path, lines: &[String]) -> Result<(), String> {
    let mut text = lines.join("\n");
    if !text.is_empty() {
        text.push('\n');
    }
    let tmp = path.with_extension("edit.tmp");
    std::fs::write(&tmp, text).map_err(|e| format!("history: {e}"))?;
    std::fs::rename(&tmp, path).map_err(|e| format!("history: {e}"))
}

/// Delete one entry, as returned by `read` (with its `_line`). Refuses if that line no longer
/// holds the same entry. Returns the removed line, for `restore`.
pub fn delete(path: &Path, entry: &Value) -> Result<String, String> {
    let line = entry["_line"].as_u64().ok_or("that entry has no position")? as usize;
    let text = std::fs::read_to_string(path).map_err(|e| format!("history: {e}"))?;
    let mut lines: Vec<String> = text.lines().map(str::to_string).collect();
    let same = lines
        .get(line)
        .and_then(|l| serde_json::from_str::<Value>(l).ok())
        .is_some_and(|v| v == without_line(entry));
    if !same {
        return Err("History changed; reopen it and try again".into());
    }
    let removed = lines.remove(line);
    write_lines(path, &lines)?;
    Ok(removed)
}

/// Undo a `delete`: put the removed line back where it was.
pub fn restore(path: &Path, line: usize, removed: &str) -> Result<(), String> {
    serde_json::from_str::<Value>(removed).map_err(|_| "nothing to restore".to_string())?;
    let text = std::fs::read_to_string(path).unwrap_or_default();
    let mut lines: Vec<String> = text.lines().map(str::to_string).collect();
    lines.insert(line.min(lines.len()), removed.to_string());
    write_lines(path, &lines)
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
    fn delete_one_entry_and_undo() {
        let p = std::env::temp_dir().join(format!("dictate-history-delete-{}.jsonl", std::process::id()));
        let _ = std::fs::remove_file(&p);
        for t in ["one", "two", "three"] {
            append(&p, &json!({"text": t})).unwrap();
        }
        let rows = read(&p, 10);
        let two = rows.iter().find(|r| r["text"] == "two").unwrap().clone();
        assert_eq!(two["_line"], 1);
        let removed = delete(&p, &two).unwrap();
        let texts = |p: &Path| read(p, 10).iter().map(|r| r["text"].as_str().unwrap().to_string()).collect::<Vec<_>>();
        assert_eq!(texts(&p), ["three", "one"]);
        assert!(delete(&p, &two).is_err(), "a stale entry is not deleted twice");
        restore(&p, 1, &removed).unwrap();
        assert_eq!(texts(&p), ["three", "two", "one"]);
        // deleting the only entry leaves an empty history that still accepts new dictations
        for r in read(&p, 10) {
            let fresh = read(&p, 10).into_iter().find(|x| x["text"] == r["text"]).unwrap();
            delete(&p, &fresh).unwrap();
        }
        assert!(read(&p, 10).is_empty());
        append(&p, &json!({"text": "new"})).unwrap();
        assert_eq!(texts(&p), ["new"]);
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
