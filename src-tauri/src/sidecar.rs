//! Runs the Python engine (`python -m dictation_engine serve`) and speaks its protocol:
//! framed binary messages on stdin, one JSON object per line on stdout.
//! See wispr-eval/dictation_engine/serve.py for the other side.

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{channel, Sender};

use serde_json::Value;

/// 1 byte kind + 4 byte little-endian length + payload.
pub fn frame(kind: u8, payload: &[u8]) -> Vec<u8> {
    let mut v = Vec::with_capacity(5 + payload.len());
    v.push(kind);
    v.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    v.extend_from_slice(payload);
    v
}

/// Where the engine lives, looked up when the app runs: DICTATE_ENGINE_DIR, then the
/// `engine` folder installed beside the exe (the bundled engine), then, for development
/// builds, the wispr-eval folder next to the source and Desktop\Dictation App\wispr-eval.
pub fn engine_dir() -> PathBuf {
    let mut candidates = Vec::new();
    if let Some(d) = std::env::var_os("DICTATE_ENGINE_DIR") {
        candidates.push(PathBuf::from(d));
    }
    if let Some(dir) = std::env::current_exe().ok().and_then(|p| p.parent().map(|p| p.to_path_buf())) {
        candidates.push(dir.join("engine"));
    }
    candidates.push(PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/../../wispr-eval")));
    if let Some(home) = std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")) {
        let home = PathBuf::from(home);
        for desktop in [home.join("Desktop"), home.join("OneDrive").join("Desktop")] {
            candidates.push(desktop.join("Dictation App").join("wispr-eval"));
        }
    }
    pick_engine_dir(&candidates)
}

/// The first candidate that holds the engine package, else the first one (for the error).
pub fn pick_engine_dir(candidates: &[PathBuf]) -> PathBuf {
    candidates
        .iter()
        .find(|d| d.join("dictation_engine").join("__main__.py").exists())
        .or_else(|| candidates.first())
        .cloned()
        .unwrap_or_else(|| PathBuf::from("wispr-eval"))
}

/// The Python that runs the engine: the private copy bundled with the app, else the
/// development virtualenv, else whatever `python` is on PATH.
pub fn python_for(dir: &PathBuf) -> PathBuf {
    let bundled = dir.join("python").join(if cfg!(windows) { "python.exe" } else { "bin/python3" });
    let venv = if cfg!(windows) { dir.join(".venv/Scripts/python.exe") } else { dir.join(".venv/bin/python") };
    [bundled, venv].into_iter().find(|p| p.exists()).unwrap_or_else(|| PathBuf::from("python"))
}

pub struct Sidecar {
    child: Option<Child>,
    tx: Option<Sender<Vec<u8>>>,
    args: Vec<String>,
}

impl Sidecar {
    pub fn new() -> Self {
        Self { child: None, tx: None, args: Vec::new() }
    }

    /// Extra `serve` arguments (e.g. the cleanup style). Used from the next start.
    pub fn set_args(&mut self, args: Vec<String>) {
        self.args = args;
    }

    /// Start the engine if it is not running. `on_line` is called (on a reader thread) for
    /// every JSON line the engine prints; `on_exit` when its stdout closes. `env` supplies
    /// extra environment variables (the API keys) and is only called when starting.
    pub fn ensure_running<F, G, E>(&mut self, on_line: F, on_exit: G, env: E) -> Result<Sender<Vec<u8>>, String>
    where
        F: Fn(Value) + Send + 'static,
        G: FnOnce() + Send + 'static,
        E: FnOnce() -> Vec<(String, String)>,
    {
        if let (Some(child), Some(tx)) = (self.child.as_mut(), self.tx.as_ref()) {
            if matches!(child.try_wait(), Ok(None)) {
                return Ok(tx.clone());
            }
        }
        let dir = engine_dir();
        let mut cmd = Command::new(python_for(&dir));
        cmd.args(["-m", "dictation_engine", "serve"])
            .args(&self.args)
            .envs(env())
            .current_dir(&dir)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("could not start the engine in {}: {e}", dir.display()))?;
        let mut stdin = child.stdin.take().ok_or("engine stdin unavailable")?;
        let stdout = child.stdout.take().ok_or("engine stdout unavailable")?;

        let (tx, rx) = channel::<Vec<u8>>();
        std::thread::spawn(move || {
            for buf in rx {
                if stdin.write_all(&buf).and_then(|_| stdin.flush()).is_err() {
                    break;
                }
            }
        });
        std::thread::spawn(move || {
            for line in BufReader::new(stdout).lines() {
                let Ok(line) = line else { break };
                if let Ok(v) = serde_json::from_str::<Value>(&line) {
                    on_line(v);
                }
            }
            on_exit();
        });
        self.child = Some(child);
        self.tx = Some(tx.clone());
        Ok(tx)
    }

    pub fn shutdown(&mut self) {
        if let Some(tx) = self.tx.take() {
            let _ = tx.send(frame(b'Q', b""));
        }
        if let Some(mut child) = self.child.take() {
            for _ in 0..20 {
                if matches!(child.try_wait(), Ok(Some(_))) {
                    return;
                }
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            let _ = child.kill();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frame_layout_matches_serve_py() {
        assert_eq!(frame(b'E', b""), vec![b'E', 0, 0, 0, 0]);
        assert_eq!(frame(b'A', &[1, 2, 3]), vec![b'A', 3, 0, 0, 0, 1, 2, 3]);
        let big = vec![0u8; 70_000];
        assert_eq!(&frame(b'A', &big)[1..5], &70_000u32.to_le_bytes());
    }

    #[test]
    fn engine_dir_is_the_first_folder_that_has_the_engine() {
        let root = std::env::temp_dir().join(format!("dictate-engine-dir-{}", std::process::id()));
        let (a, b, c) = (root.join("a"), root.join("b"), root.join("c"));
        for d in [&b, &c] {
            std::fs::create_dir_all(d.join("dictation_engine")).unwrap();
            std::fs::write(d.join("dictation_engine").join("__main__.py"), "").unwrap();
        }
        assert_eq!(pick_engine_dir(&[a.clone(), b.clone(), c.clone()]), b);
        assert_eq!(pick_engine_dir(&[a.clone()]), a); // none found: the first, for the error
        let _ = std::fs::remove_dir_all(&root);
    }

    /// Runs the real Python sidecar if the engine's venv exists: start, a little silence,
    /// end -> a "silence" result. Needs no API keys and touches no network.
    #[test]
    fn talks_to_the_real_engine() {
        let dir = engine_dir();
        if !python_for(&dir).exists() {
            eprintln!("skipping: no engine venv at {}", dir.display());
            return;
        }
        let (line_tx, line_rx) = channel::<Value>();
        let mut sc = Sidecar::new();
        std::env::set_var("DICTATION_EVAL_NO_DOTENV", "1");
        let tx = sc.ensure_running(move |v| { let _ = line_tx.send(v); }, || {}, Vec::new).expect("spawn");
        let wait = |rx: &std::sync::mpsc::Receiver<Value>| rx.recv_timeout(std::time::Duration::from_secs(20)).expect("line");
        assert_eq!(wait(&line_rx)["type"], "ready");
        tx.send(frame(b'S', br#"{"sample_rate": 16000}"#)).unwrap();
        tx.send(frame(b'A', &vec![0u8; 16_000])).unwrap(); // 0.5 s of silence
        tx.send(frame(b'E', b"")).unwrap();
        let r = wait(&line_rx);
        assert_eq!(r["type"], "result");
        assert_eq!(r["asr_path"], "silence");
        assert_eq!(r["text"], "");
        sc.shutdown();
    }
}
