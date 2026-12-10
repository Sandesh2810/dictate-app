//! Behaviour when installed from the Microsoft Store (an MSIX package).
//!
//! A packaged app cannot register itself in the registry's Run key (its registry writes are
//! private to the package), so "Start with Windows" uses the startup task declared in
//! msix/AppxManifest.xml instead, and the app learns it was started at sign-in from its
//! activation kind (a startup task cannot pass `--minimized`).

pub const STARTUP_TASK_ID: &str = "DictateStartup";

#[cfg(windows)]
mod imp {
    use windows::core::HSTRING;
    use windows::ApplicationModel::Activation::ActivationKind;
    use windows::ApplicationModel::{AppInstance, Package, StartupTask, StartupTaskState};
    use windows::Win32::System::WinRT::{RoInitialize, RO_INIT_MULTITHREADED};

    /// Run WinRT work on a fresh thread in the multithreaded apartment: the window's thread
    /// is single-threaded, and blocking it on an async WinRT call can hang the UI.
    fn on_mta<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> T {
        std::thread::spawn(move || {
            let _ = unsafe { RoInitialize(RO_INIT_MULTITHREADED) };
            f()
        })
        .join()
        .expect("WinRT helper thread panicked")
    }

    pub fn is_packaged() -> bool {
        static PACKAGED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
        *PACKAGED.get_or_init(|| on_mta(|| Package::Current().is_ok()))
    }

    pub fn launched_at_startup() -> bool {
        is_packaged()
            && on_mta(|| {
                AppInstance::GetActivatedEventArgs()
                    .ok()
                    .and_then(|a| a.Kind().ok())
                    .map(|k| k == ActivationKind::StartupTask)
                    .unwrap_or(false)
            })
    }

    fn task() -> Result<StartupTask, String> {
        StartupTask::GetAsync(&HSTRING::from(super::STARTUP_TASK_ID))
            .and_then(|op| op.get())
            .map_err(|e| format!("startup task: {e}"))
    }

    pub fn startup_enabled() -> bool {
        on_mta(|| {
            task()
                .and_then(|t| t.State().map_err(|e| e.to_string()))
                .map(|s| s == StartupTaskState::Enabled || s == StartupTaskState::EnabledByPolicy)
                .unwrap_or(false)
        })
    }

    pub fn set_startup(on: bool) -> Result<(), String> {
        on_mta(move || set_startup_here(on))
    }

    fn set_startup_here(on: bool) -> Result<(), String> {
        let t = task()?;
        if !on {
            return t.Disable().map_err(|e| format!("start with Windows: {e}"));
        }
        let state = t.RequestEnableAsync().and_then(|op| op.get()).map_err(|e| format!("start with Windows: {e}"))?;
        match state {
            StartupTaskState::Enabled | StartupTaskState::EnabledByPolicy => Ok(()),
            StartupTaskState::DisabledByUser => {
                Err("Windows has this turned off: turn Dictate on in Task Manager > Startup apps".into())
            }
            _ => Err("Windows did not allow Dictate to start with it (it may be blocked by a policy)".into()),
        }
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn is_packaged() -> bool {
        false
    }
    pub fn launched_at_startup() -> bool {
        false
    }
    pub fn startup_enabled() -> bool {
        false
    }
    pub fn set_startup(_on: bool) -> Result<(), String> {
        Err("not packaged".into())
    }
}

pub use imp::*;

#[cfg(test)]
mod tests {
    #[test]
    fn a_test_run_is_not_packaged() {
        assert!(!super::is_packaged());
        assert!(!super::launched_at_startup());
    }
}
