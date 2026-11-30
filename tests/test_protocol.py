import json
import tempfile
import unittest
from pathlib import Path

from token_meter.protocol import (
    SYSTEM_PROMPT,
    SYSTEM_TOKENS,
    TokenEngine,
    estimate_tokens,
    redact_title,
)
from token_meter.store import SessionStore, render_report
from token_meter.win_input import KBDLLHOOKSTRUCT, MSLLHOOKSTRUCT, assert_struct_layout
import ctypes


class EstimateTests(unittest.TestCase):
    def test_buckets(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)
        self.assertEqual(estimate_tokens("中"), 2)
        self.assertEqual(estimate_tokens("a中"), 3)
        self.assertEqual(estimate_tokens('{"action":"type","text":""}'), 7)

    def test_system_prompt_uses_same_estimator(self):
        self.assertEqual(SYSTEM_TOKENS, estimate_tokens(SYSTEM_PROMPT))
        self.assertGreater(SYSTEM_TOKENS, 0)


class EngineTests(unittest.TestCase):
    def test_type_burst_merges_and_splits(self):
        engine = TokenEngine()
        engine.note_foreground("notepad.exe", "a.txt", 0)
        engine.note_char(1.0)
        engine.note_char(2.0)
        engine.note_char(2.9)
        self.assertEqual(engine.turns, 0)
        closed = engine.poll(5.0)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["kind"], "type")
        self.assertEqual(closed[0]["detail"]["key_count"], 3)
        engine.note_char(10.0)
        later = engine.poll(13.0)
        self.assertEqual(later[0]["detail"]["key_count"], 1)
        self.assertEqual(engine.turns, 2)

    def test_click_suppresses_following_switch(self):
        engine = TokenEngine()
        engine.note_foreground("a.exe", "A", 0)
        clicks = engine.note_click("left", 1)
        self.assertEqual([item["kind"] for item in clicks], ["click"])
        hidden = engine.note_foreground("b.exe", "B", 1.7)
        self.assertEqual(hidden, [])
        shown = engine.note_foreground("c.exe", "C", 2.6)
        self.assertEqual([item["kind"] for item in shown], ["switch_window"])
        self.assertEqual(shown[0]["detail"]["to_app"], "c.exe")

    def test_hotkey_repeat_and_scroll_merge(self):
        engine = TokenEngine()
        engine.note_foreground("a.exe", "A", 0)
        first = engine.note_hotkey("Ctrl+S", 1)
        repeat = engine.note_hotkey("Ctrl+S", 1.4)
        self.assertEqual(len(first), 1)
        self.assertEqual(repeat, [])
        actions = []
        actions += engine.note_scroll("down", 3)
        actions += engine.note_scroll("down", 3.5)
        actions += engine.note_scroll("up", 3.6)
        actions += engine.poll(5)
        self.assertEqual(actions[0]["detail"], {"direction": "down", "notches": 2})
        self.assertEqual(actions[1]["detail"], {"direction": "up", "notches": 1})

    def test_sensitive_title_not_kept(self):
        self.assertEqual(redact_title("chrome.exe", "请输入密码"), "[标题已省略]")
        engine = TokenEngine()
        engine.note_foreground("keepass.exe", "银行账户", 0)
        self.assertEqual(engine.current_title, "[标题已省略]")

    def test_totals_match_actions_and_history_is_capped(self):
        engine = TokenEngine()
        engine.note_foreground("a.exe", "A", 0)
        actions = []
        for index in range(1, 21):
            actions += engine.note_foreground(f"app{index}.exe", f"T{index}", float(index))
        self.assertEqual(engine.turns, 20)
        self.assertEqual(len(engine.history), 8)
        self.assertEqual(sum(item["input_tokens"] for item in actions), engine.input_uncached)
        snap = engine.snapshot()
        self.assertEqual(snap["headline_tokens"], snap["input_tokens_resend_system"] + snap["output_tokens_high"])
        self.assertEqual(snap["alternate_tokens"], snap["input_tokens_system_once"] + snap["output_tokens_low"])
        self.assertLess(snap["alternate_tokens"], snap["headline_tokens"])
        self.assertGreater(actions[1]["input_tokens"], actions[0]["input_tokens"])
        self.assertEqual(snap["calibration"], {"abcd": 1, "abcde": 2, "cjk": 2, "system_prompt": SYSTEM_TOKENS})

    def test_type_output_bounds(self):
        engine = TokenEngine()
        engine.note_foreground("a.exe", "A", 0)
        for offset in range(5):
            engine.note_char(1 + offset * 0.1)
        action = engine.poll(4)[0]
        self.assertEqual(action["output_tokens_low"], 9)
        self.assertEqual(action["output_tokens_high"], 12)


class StoreTests(unittest.TestCase):
    def test_report_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(Path(tmp))
            store.append({"record": "session_start"})
            engine = TokenEngine()
            payload = engine.snapshot()
            payload.update(
                {
                    "started_at": "t0",
                    "updated_at": "t1",
                    "session_dir": tmp,
                    "actions_path": str(store.actions_path),
                    "dropped_while_paused": 0,
                    "dropped_queue": 0,
                }
            )
            store.write_report(payload, render_report(payload))
            store.close()
            saved = json.loads(store.report_json.read_text(encoding="utf-8"))
            self.assertEqual(saved["headline_tokens"], 0)
            text = store.report_txt.read_text(encoding="utf-8")
            self.assertIn("文字协议主估算: 0 token", text)
            self.assertIn("这不是模型 API 的真实账单", text)
            self.assertTrue(store.actions_path.read_text(encoding="utf-8").strip())


class LayoutTests(unittest.TestCase):
    def test_hook_structs_match_64bit_windows(self):
        self.assertEqual(ctypes.sizeof(ctypes.c_void_p), 8)
        self.assertEqual(ctypes.sizeof(KBDLLHOOKSTRUCT), 24)
        self.assertEqual(ctypes.sizeof(MSLLHOOKSTRUCT), 32)
        assert_struct_layout()


if __name__ == "__main__":
    unittest.main()
