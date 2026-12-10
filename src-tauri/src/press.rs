//! Hotkey behaviour, kept free of OS calls so it can be unit-tested.
//!
//! * Hold the hotkey and talk; release to finish (push-to-talk).
//! * Tap it (release within `tap`) to start hands-free; tap again to finish.
//! * Key auto-repeat while holding is ignored.

use std::time::{Duration, Instant};

#[derive(Debug, PartialEq, Eq, Clone, Copy)]
pub enum Action {
    None,
    Start,
    Stop,
    Cancel,
}

pub struct PressLogic {
    tap: Duration,
    recording: bool,
    latched: bool,
    swallow_release: bool,
    pressed_at: Option<Instant>,
}

impl PressLogic {
    pub fn new(tap: Duration) -> Self {
        Self { tap, recording: false, latched: false, swallow_release: false, pressed_at: None }
    }

    #[cfg_attr(not(test), allow(dead_code))] // used by tests; the tray will show it later
    pub fn is_recording(&self) -> bool {
        self.recording
    }

    pub fn on_press(&mut self, now: Instant) -> Action {
        if self.recording {
            if self.latched {
                // second tap of a hands-free dictation: finish it
                self.recording = false;
                self.latched = false;
                self.swallow_release = true;
                return Action::Stop;
            }
            return Action::None; // auto-repeat while held
        }
        self.recording = true;
        self.swallow_release = false;
        self.pressed_at = Some(now);
        Action::Start
    }

    pub fn on_release(&mut self, now: Instant) -> Action {
        if self.swallow_release {
            self.swallow_release = false;
            return Action::None;
        }
        if !self.recording || self.latched {
            return Action::None;
        }
        let held = self.pressed_at.map(|t| now.saturating_duration_since(t)).unwrap_or_default();
        if held < self.tap {
            self.latched = true; // a quick tap: keep listening hands-free
            return Action::None;
        }
        self.recording = false;
        Action::Stop
    }

    /// Another key was pressed while the dictation key was held: it was a shortcut such as
    /// Right Ctrl + C, so throw the recording away. A hands-free dictation is not affected.
    pub fn on_interrupt(&mut self) -> Action {
        if self.recording && !self.latched {
            self.reset();
            return Action::Cancel;
        }
        Action::None
    }

    /// Reset after an error (e.g. no microphone) so the next press starts cleanly.
    pub fn reset(&mut self) {
        self.recording = false;
        self.latched = false;
        self.swallow_release = false;
        self.pressed_at = None;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn ms(n: u64) -> Duration {
        Duration::from_millis(n)
    }

    #[test]
    fn hold_to_talk() {
        let t0 = Instant::now();
        let mut p = PressLogic::new(ms(250));
        assert_eq!(p.on_press(t0), Action::Start);
        assert_eq!(p.on_press(t0 + ms(100)), Action::None); // auto-repeat
        assert_eq!(p.on_release(t0 + ms(1500)), Action::Stop);
        assert!(!p.is_recording());
    }

    #[test]
    fn tap_tap_hands_free() {
        let t0 = Instant::now();
        let mut p = PressLogic::new(ms(250));
        assert_eq!(p.on_press(t0), Action::Start);
        assert_eq!(p.on_release(t0 + ms(120)), Action::None);
        assert!(p.is_recording());
        assert_eq!(p.on_press(t0 + ms(8000)), Action::Stop);
        assert_eq!(p.on_release(t0 + ms(8100)), Action::None);
        assert_eq!(p.on_press(t0 + ms(9000)), Action::Start); // next dictation starts normally
    }

    #[test]
    fn shortcut_while_holding_cancels_but_not_hands_free() {
        let t0 = Instant::now();
        let mut p = PressLogic::new(ms(250));
        assert_eq!(p.on_press(t0), Action::Start);
        assert_eq!(p.on_interrupt(), Action::Cancel);
        assert_eq!(p.on_release(t0 + ms(400)), Action::None);
        assert!(!p.is_recording());
        // hands-free: typing elsewhere does not cancel it
        assert_eq!(p.on_press(t0 + ms(1000)), Action::Start);
        assert_eq!(p.on_release(t0 + ms(1100)), Action::None);
        assert_eq!(p.on_interrupt(), Action::None);
        assert_eq!(p.on_press(t0 + ms(5000)), Action::Stop);
    }

    #[test]
    fn stray_release_and_reset() {
        let t0 = Instant::now();
        let mut p = PressLogic::new(ms(250));
        assert_eq!(p.on_release(t0), Action::None);
        assert_eq!(p.on_press(t0), Action::Start);
        p.reset();
        assert_eq!(p.on_release(t0 + ms(900)), Action::None);
        assert_eq!(p.on_press(t0 + ms(1000)), Action::Start);
    }
}
