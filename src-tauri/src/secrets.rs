//! API keys, kept in Windows Credential Manager (encrypted with the user's Windows login,
//! never in a file the app ships or a settings file). The app reads them only to hand them
//! to the engine process as environment variables; they are never sent to the window.

/// (environment variable the engine reads, label, required)
pub const KEYS: &[(&str, &str, bool)] = &[
    ("DEEPGRAM_API_KEY", "Deepgram (speech to text)", true),
    ("ANTHROPIC_API_KEY", "Anthropic Claude (grammar fixing)", true),
    ("GROQ_API_KEY", "Groq (backup speech to text, optional)", false),
];

pub fn is_known(name: &str) -> bool {
    KEYS.iter().any(|(n, _, _)| *n == name)
}

/// Keys that are stored, as environment variables for the engine.
pub fn engine_env() -> Vec<(String, String)> {
    KEYS.iter()
        .filter_map(|(n, _, _)| get(n).map(|v| (n.to_string(), v)))
        .collect()
}

/// Basic sanity check before storing: no spaces or line breaks, a plausible length.
pub fn check(value: &str) -> Result<String, String> {
    let v = value.trim();
    if v.len() < 16 || v.len() > 512 {
        return Err("that does not look like an API key (wrong length)".into());
    }
    if v.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err("an API key cannot contain spaces or line breaks".into());
    }
    Ok(v.to_string())
}

fn target(name: &str) -> String {
    format!("Dictate/{name}")
}

#[cfg(windows)]
mod imp {
    use std::ptr::null_mut;
    use windows_sys::Win32::Security::Credentials::{
        CredDeleteW, CredFree, CredReadW, CredWriteW, CREDENTIALW, CRED_PERSIST_LOCAL_MACHINE, CRED_TYPE_GENERIC,
    };

    fn wide(s: &str) -> Vec<u16> {
        s.encode_utf16().chain(std::iter::once(0)).collect()
    }

    pub fn get(name: &str) -> Option<String> {
        let t = wide(&super::target(name));
        let mut cred: *mut CREDENTIALW = null_mut();
        unsafe {
            if CredReadW(t.as_ptr(), CRED_TYPE_GENERIC, 0, &mut cred) == 0 || cred.is_null() {
                return None;
            }
            let c = &*cred;
            let bytes = std::slice::from_raw_parts(c.CredentialBlob, c.CredentialBlobSize as usize).to_vec();
            CredFree(cred as *const _);
            String::from_utf8(bytes).ok().filter(|s| !s.is_empty())
        }
    }

    pub fn set(name: &str, value: &str) -> Result<(), String> {
        let mut t = wide(&super::target(name));
        let mut user = wide("Dictate");
        let mut blob = value.as_bytes().to_vec();
        unsafe {
            let mut c: CREDENTIALW = std::mem::zeroed();
            c.Type = CRED_TYPE_GENERIC;
            c.TargetName = t.as_mut_ptr();
            c.UserName = user.as_mut_ptr();
            c.CredentialBlobSize = blob.len() as u32;
            c.CredentialBlob = blob.as_mut_ptr();
            c.Persist = CRED_PERSIST_LOCAL_MACHINE;
            if CredWriteW(&c, 0) == 0 {
                return Err(format!("could not save the key: {}", std::io::Error::last_os_error()));
            }
        }
        Ok(())
    }

    pub fn delete(name: &str) -> Result<(), String> {
        let t = wide(&super::target(name));
        unsafe {
            if CredDeleteW(t.as_ptr(), CRED_TYPE_GENERIC, 0) == 0 {
                let e = std::io::Error::last_os_error();
                if e.raw_os_error() != Some(1168) {
                    // 1168 = ERROR_NOT_FOUND: already gone
                    return Err(format!("could not remove the key: {e}"));
                }
            }
        }
        Ok(())
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn get(_name: &str) -> Option<String> {
        None
    }
    pub fn set(_name: &str, _value: &str) -> Result<(), String> {
        Err("key storage is only implemented on Windows".into())
    }
    pub fn delete(_name: &str) -> Result<(), String> {
        Ok(())
    }
}

pub use imp::{delete, get, set};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_things_that_are_not_keys() {
        assert!(check("short").is_err());
        assert!(check("abcdefghij klmnopqrstuvwxyz").is_err());
        assert!(check(&"x".repeat(600)).is_err());
        assert_eq!(check("  sk-ant-abcdefghijklmnop\n").unwrap(), "sk-ant-abcdefghijklmnop");
        assert!(is_known("GROQ_API_KEY") && !is_known("PATH"));
    }

    /// Round trip through the real Credential Manager under a test-only name.
    #[cfg(windows)]
    #[test]
    fn credential_manager_round_trip() {
        let name = format!("TEST_KEY_{}", std::process::id());
        let value = "test-value-not-a-real-key-0123456789";
        set(&name, value).unwrap();
        assert_eq!(get(&name).as_deref(), Some(value));
        delete(&name).unwrap();
        assert_eq!(get(&name), None);
        delete(&name).unwrap(); // deleting twice is fine
    }
}
