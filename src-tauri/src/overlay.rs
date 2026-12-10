//! The floating dictation bar must never take the keyboard away from the app the user is
//! typing in, or the paste would land in the bar. Two layers of protection:
//! 1. the bar window gets WS_EX_NOACTIVATE (clicks do not activate it) and is shown with
//!    SW_SHOWNOACTIVATE;
//! 2. the app that had focus when the dictation started is remembered, and focus is handed
//!    back to it after a bar click and before pasting (WebView2 can still grab focus).

#[cfg(windows)]
mod imp {
    use std::ffi::c_void;
    use std::sync::atomic::{AtomicIsize, Ordering};
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetForegroundWindow, GetWindowLongPtrW, GetWindowThreadProcessId, SetForegroundWindow,
        SetWindowLongPtrW, SetWindowPos, ShowWindow, GWL_EXSTYLE, HWND_TOPMOST, SWP_NOACTIVATE,
        SWP_NOMOVE, SWP_NOSIZE, SW_SHOWNOACTIVATE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };

    static TARGET: AtomicIsize = AtomicIsize::new(0);

    fn ours(h: HWND) -> bool {
        let mut pid = 0u32;
        unsafe { GetWindowThreadProcessId(h, &mut pid) };
        pid == std::process::id()
    }

    /// Remember the window the user is typing in (ignored if it is one of ours).
    pub fn remember_target() {
        let h = unsafe { GetForegroundWindow() };
        if !h.is_null() && !ours(h) {
            TARGET.store(h as isize, Ordering::SeqCst);
        }
    }

    /// Give focus back to that window if one of our windows took it. Returns true if it
    /// had to move focus (the caller then waits a moment before typing).
    pub fn restore_target() -> bool {
        let t = TARGET.load(Ordering::SeqCst) as HWND;
        let fg = unsafe { GetForegroundWindow() };
        if t.is_null() || fg == t || (!fg.is_null() && !ours(fg)) {
            return false;
        }
        unsafe { SetForegroundWindow(t) != 0 }
    }

    pub fn make_no_activate(hwnd: isize) {
        let h = hwnd as *mut c_void as HWND;
        unsafe {
            let ex = GetWindowLongPtrW(h, GWL_EXSTYLE);
            SetWindowLongPtrW(h, GWL_EXSTYLE, ex | (WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW) as isize);
        }
    }

    pub fn show_no_activate(hwnd: isize) {
        let h = hwnd as *mut c_void as HWND;
        unsafe {
            ShowWindow(h, SW_SHOWNOACTIVATE);
            SetWindowPos(h, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
        }
    }
}

#[cfg(not(windows))]
mod imp {
    pub fn remember_target() {}
    pub fn restore_target() -> bool {
        false
    }
    pub fn make_no_activate(_hwnd: isize) {}
    pub fn show_no_activate(_hwnd: isize) {}
}

pub use imp::*;
