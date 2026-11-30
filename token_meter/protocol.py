"""文字版电脑代理的 token 估算协议。纯函数，不读键盘、不写文件。

主数字是协议内的估算，不是模型 API 账单，也不含截图 token。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

PROTOCOL_ID = "P0-text-agent-v1"
ESTIMATOR_ID = "char-bucket-v1"

HISTORY_TURNS = 8
TYPE_GAP_S = 2.0
SCROLL_GAP_S = 0.8
HOTKEY_REPEAT_S = 0.5
FOCUS_SUPPRESS_S = 0.8
TITLE_MAX = 80

SYSTEM_PROMPT = (
    "你是电脑操作代理。每一轮你会看到当前窗口和最近的动作摘要。"
    "只输出一个 JSON 动作，不要解释。"
    "允许的动作：switch_window、click、type、hotkey、scroll。"
)

ASSUMPTIONS = (
    "一次合并后的动作算代理的一轮。空闲不产生轮次，所以主数字低于定时截图轮询的代理。",
    "连续打字：间隔不超过 2.0 秒且窗口不变，合并为一轮。只计物理按键次数，不保存按了什么。",
    "滚动：0.8 秒内、同一方向、同一窗口，合并为一轮。",
    "热键连发：同一个热键在 0.5 秒内重复按下，只计一轮。",
    "点击或热键之后 0.8 秒内的前台窗口变化，不再另计 switch_window。",
    "观察是文字：程序名加最多 80 字窗口标题加动作细节。不截图，主数字不含图像 token。",
    "每一轮输入都包含系统提示和最近 8 轮摘要。另给一列「系统提示只计一次」作对照。",
    "打字的输出下界：JSON 骨架加上每 4 个物理键 1 token。上界：骨架加上每个物理键 1 token。",
    "其它动作的输出就是一条 JSON，下界等于上界。",
    "估计器 char-bucket-v1 不是任何模型的分词器：连续 ASCII 每 4 个字符向上取整为 1 token，每个非 ASCII 字符 2 token。同一条日志用这个估计器会得到同一个数，但和 API 返回的 usage 不必相等。",
    "动作记在当时已知的前台窗口上。前台大约每 0.2 秒采一次，窗口归属可能差一轮。",
    "标题只做了很少的关键词省略，不是脱敏器。日志只留在本机，程序不上传。",
    "自启发生在用户登录之后，不是按电源键的那一瞬间。报告大约每 3 秒重写，断电最多丢掉这 3 秒里还没合并完的动作。",
)


def estimate_tokens(text: str) -> int:
    """char-bucket-v1。空字符串为 0。"""
    if not text:
        return 0
    tokens = 0
    ascii_run = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_run += 1
            continue
        if ascii_run:
            tokens += (ascii_run + 3) // 4
            ascii_run = 0
        tokens += 2
    if ascii_run:
        tokens += (ascii_run + 3) // 4
    return tokens


SYSTEM_TOKENS = estimate_tokens(SYSTEM_PROMPT)

_SENSITIVE_APP = ("keepass", "1password", "bitwarden", "lastpass")
_SENSITIVE_TITLE = ("密码", "password", "passwd", "验证码", "otp", "credential")


def redact_title(app: str, title: str) -> str:
    app_l = (app or "").lower()
    raw = title or ""
    if any(name in app_l for name in _SENSITIVE_APP):
        return "[标题已省略]"
    low = raw.lower()
    if any(word in raw or word in low for word in _SENSITIVE_TITLE):
        return "[标题已省略]"
    collapsed = " ".join(raw.split())
    if len(collapsed) > TITLE_MAX:
        return collapsed[:TITLE_MAX] + "…"
    return collapsed


def output_bounds(kind: str, detail: dict) -> tuple[int, int]:
    if kind == "type":
        n = int(detail["key_count"])
        base = estimate_tokens('{"action":"type","text":""}')
        return base + (n + 3) // 4, base + n
    payload = {"action": kind}
    for key in sorted(detail):
        payload[key] = detail[key]
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    n = estimate_tokens(text)
    return n, n


def _detail_text(detail: dict) -> str:
    if not detail:
        return "-"
    return ", ".join(f"{key}={detail[key]}" for key in sorted(detail))


def observation_text(kind: str, app: str, title: str, detail: dict) -> str:
    return f"窗口: {app} | {title}\n动作: {kind}\n细节: {_detail_text(detail)}"


def summary_line(kind: str, app: str, detail: dict) -> str:
    return f"{kind} {app} {_detail_text(detail)}"


@dataclass
class TokenEngine:
    """把前台变化和输入事件收成动作轮，并累计 token。

    时间参数用单调时钟，单位秒。调用方保证同一条时间线。
    """

    history: list[str] = field(default_factory=list)
    turns: int = 0
    input_uncached: int = 0
    input_variable: int = 0
    output_low: int = 0
    output_high: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)
    current_app: str | None = None
    current_title: str = ""
    pending_type: dict | None = None
    pending_scroll: dict | None = None
    last_hotkey_name: str | None = None
    last_hotkey_ts: float | None = None
    suppress_switch_until: float = -1.0
    system_tokens: int = SYSTEM_TOKENS

    def note_foreground(self, app: str, title: str, now: float) -> list[dict]:
        app = app or "unknown"
        title = redact_title(app, title)
        if self.current_app is None:
            self.current_app = app
            self.current_title = title
            return []
        if app == self.current_app and title == self.current_title:
            return []
        actions = self._flush_open_bursts()
        old_app, old_title = self.current_app, self.current_title
        self.current_app = app
        self.current_title = title
        if now >= self.suppress_switch_until:
            actions.append(
                self._emit(
                    "switch_window",
                    old_app,
                    old_title,
                    {"to_app": app, "to_title": title},
                )
            )
        return actions

    def note_char(self, now: float) -> list[dict]:
        self._ensure_window()
        pending = self.pending_type
        same_window = (
            pending is not None
            and pending["app"] == self.current_app
            and pending["title"] == self.current_title
            and now - pending["last"] <= TYPE_GAP_S
        )
        if same_window:
            pending["last"] = now
            pending["key_count"] += 1
            return []
        actions = self._flush_type()
        self.pending_type = {
            "app": self.current_app,
            "title": self.current_title,
            "key_count": 1,
            "last": now,
        }
        return actions

    def note_hotkey(self, name: str, now: float) -> list[dict]:
        self._ensure_window()
        self.suppress_switch_until = now + FOCUS_SUPPRESS_S
        if (
            self.last_hotkey_name == name
            and self.last_hotkey_ts is not None
            and now - self.last_hotkey_ts <= HOTKEY_REPEAT_S
        ):
            self.last_hotkey_ts = now
            return []
        actions = self._flush_open_bursts()
        actions.append(
            self._emit(
                "hotkey",
                self.current_app,
                self.current_title,
                {"name": name},
            )
        )
        self.last_hotkey_name = name
        self.last_hotkey_ts = now
        return actions

    def note_click(self, button: str, now: float) -> list[dict]:
        self._ensure_window()
        self.suppress_switch_until = now + FOCUS_SUPPRESS_S
        actions = self._flush_open_bursts()
        actions.append(
            self._emit(
                "click",
                self.current_app,
                self.current_title,
                {"button": button},
            )
        )
        return actions

    def note_scroll(self, direction: str, now: float) -> list[dict]:
        self._ensure_window()
        pending = self.pending_scroll
        same = (
            pending is not None
            and pending["direction"] == direction
            and pending["app"] == self.current_app
            and pending["title"] == self.current_title
            and now - pending["last"] <= SCROLL_GAP_S
        )
        if same:
            pending["last"] = now
            pending["notches"] += 1
            return []
        actions = self._flush_scroll()
        self.pending_scroll = {
            "app": self.current_app,
            "title": self.current_title,
            "direction": direction,
            "notches": 1,
            "last": now,
        }
        return actions

    def poll(self, now: float) -> list[dict]:
        actions: list[dict] = []
        if self.pending_type and now - self.pending_type["last"] > TYPE_GAP_S:
            actions += self._flush_type()
        if self.pending_scroll and now - self.pending_scroll["last"] > SCROLL_GAP_S:
            actions += self._flush_scroll()
        return actions

    def flush(self) -> list[dict]:
        return self._flush_open_bursts()

    def snapshot(self) -> dict:
        system_once = self.system_tokens + self.input_variable
        return {
            "protocol": PROTOCOL_ID,
            "estimator": ESTIMATOR_ID,
            "turns": self.turns,
            "system_tokens_once": self.system_tokens,
            "input_tokens_resend_system": self.input_uncached,
            "input_tokens_system_once": system_once,
            "output_tokens_low": self.output_low,
            "output_tokens_high": self.output_high,
            "headline_tokens": self.input_uncached + self.output_high,
            "alternate_tokens": system_once + self.output_low,
            "by_kind": dict(self.by_kind),
            "headline_definition": "每一轮都重发系统提示的输入 token，加上打字按一键一 token 的输出",
            "alternate_definition": "系统提示只计一次的输入 token，加上打字按四键一 token 的输出",
            "calibration": {
                "abcd": estimate_tokens("abcd"),
                "abcde": estimate_tokens("abcde"),
                "cjk": estimate_tokens("中"),
                "system_prompt": self.system_tokens,
            },
            "assumptions": list(ASSUMPTIONS),
            "system_prompt": SYSTEM_PROMPT,
        }

    def _ensure_window(self) -> None:
        if self.current_app is None:
            self.current_app = "unknown"
            self.current_title = ""

    def _flush_open_bursts(self) -> list[dict]:
        return self._flush_type() + self._flush_scroll()

    def _flush_type(self) -> list[dict]:
        pending = self.pending_type
        self.pending_type = None
        if not pending or pending["key_count"] <= 0:
            return []
        return [
            self._emit(
                "type",
                pending["app"],
                pending["title"],
                {"key_count": pending["key_count"]},
            )
        ]

    def _flush_scroll(self) -> list[dict]:
        pending = self.pending_scroll
        self.pending_scroll = None
        if not pending or pending["notches"] <= 0:
            return []
        return [
            self._emit(
                "scroll",
                pending["app"],
                pending["title"],
                {"direction": pending["direction"], "notches": pending["notches"]},
            )
        ]

    def _emit(self, kind: str, app: str, title: str, detail: dict) -> dict:
        obs = observation_text(kind, app, title, detail)
        hist = "\n".join(self.history)
        variable = estimate_tokens(obs) + (estimate_tokens(hist) if hist else 0)
        out_low, out_high = output_bounds(kind, detail)
        input_tokens = self.system_tokens + variable
        self.turns += 1
        self.input_uncached += input_tokens
        self.input_variable += variable
        self.output_low += out_low
        self.output_high += out_high
        self.by_kind[kind] = self.by_kind.get(kind, 0) + 1
        self.history.append(summary_line(kind, app, detail))
        del self.history[:-HISTORY_TURNS]
        return {
            "kind": kind,
            "app": app,
            "title": title,
            "detail": dict(detail),
            "input_tokens": input_tokens,
            "output_tokens_low": out_low,
            "output_tokens_high": out_high,
        }
