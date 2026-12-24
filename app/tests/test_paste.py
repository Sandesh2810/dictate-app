"""Pasting, lost key releases and engine errors. Windows calls are replaced, so no real
clipboard or keyboard is touched."""
import ctypes
import queue
import unittest
from unittest import mock

from dictate import app as appmod
from dictate import hook as hookmod
from dictate import keys, paste
from dictate import win32 as W


class PasteTest(unittest.TestCase):
    def setUp(self):
        self.clip, self.seq, self.sent, self.held, self.slept = "mine", 1, 0, set(), []

        def set_text(text, private=False):
            self.clip, self.seq = text, self.seq + 1

        def send():
            self.sent += 1

        def sleep(s):
            self.slept.append(s)
            self.now += s

        self.now = 0.0
        for target, name, value in (
                (paste, "get_text", lambda: self.clip), (paste, "set_text", set_text),
                (paste, "send_ctrl_v", send), (paste.time, "sleep", sleep),
                (paste.time, "monotonic", lambda: self.now),
                (W, "key_down", lambda vk: vk in self.held),
                (W, "GetClipboardSequenceNumber", lambda: self.seq)):
            p = mock.patch.object(target, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)

    def test_a_slow_app_still_gets_the_dictation(self):
        read = []
        real_sleep = paste.time.sleep

        def sleep(s):
            real_sleep(s)
            if self.sent and not read and s >= 1.0:
                read.append(self.clip)     # a busy page reads the clipboard after 1 s

        with mock.patch.object(paste.time, "sleep", sleep):
            paste.paste("hello")
        self.assertEqual(read, ["hello"])
        self.assertEqual(self.clip, "mine")

    def test_something_copied_meanwhile_is_not_overwritten(self):
        def copy():
            self.clip, self.seq = "copied by the user", self.seq + 1

        paste.paste("hello", on_sent=copy)
        self.assertEqual(self.clip, "copied by the user")

    def test_a_held_key_keeps_the_text_on_the_clipboard(self):
        self.held = {W.VK_MENU}
        with self.assertRaises(paste.LeftOnClipboard):
            paste.paste("hello")
        self.assertEqual((self.sent, self.clip), (0, "hello"))


class LostReleaseTest(unittest.TestCase):
    """Win+L, Ctrl+Alt+Del or an administrator window can eat a key release."""
    C, A, F = 0xA2, 0xA4, 0x46

    def setUp(self):
        self.held = set()
        self.hook = hookmod.KeyHook(queue.Queue())
        self.hook.configure(keys.parse_key("ctrlalt"), None)
        for target, name, value in ((W, "key_down", lambda vk: vk in self.held),
                                    (W, "CallNextHookEx", lambda *a: 0),
                                    (paste, "release_alt_masked", lambda *a: True)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def key(self, vk, down):
        kb = W.KBDLLHOOKSTRUCT(vk, 0, 0, 0, 0)
        self.hook._callback(W.HC_ACTION, W.WM_KEYDOWN if down else W.WM_KEYUP, ctypes.addressof(kb))
        (self.held.add if down else self.held.discard)(vk)

    def events(self):
        out = []
        while not self.hook.events.empty():
            out.append(self.hook.events.get()[1])
        return out

    def test_ctrl_alone_does_not_dictate_after_a_lost_alt_release(self):
        self.key(self.C, True)
        self.key(self.A, True)
        self.held.clear()            # both released where the hook could not see
        self.key(self.F, True)
        self.key(self.F, False)
        self.events()
        self.key(self.C, True)
        self.assertEqual(self.events(), [])

    def test_the_next_press_works_at_once(self):
        self.key(self.C, True)
        self.key(self.A, True)
        self.held.clear()
        self.events()
        self.key(self.C, True)
        self.key(self.A, True)
        self.assertEqual(self.events(), [keys.RELEASED, keys.PRESSED])


class EngineErrorTest(unittest.TestCase):
    def test_an_error_instead_of_a_result_ends_the_dictation(self):
        a = object.__new__(appmod.App)
        a.recorder, a.in_flight, shown = None, True, []
        a.status = lambda kind, label: None
        a.bar = lambda state, message="", fresh=False: shown.append(state) or 1
        a.bar_hide_after = lambda gen, ms: None
        a.on_engine_line({"type": "error", "message": "boom"})
        self.assertFalse(a.in_flight)
        self.assertEqual(shown, ["error"])


if __name__ == "__main__":
    unittest.main()
