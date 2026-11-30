"""可见的本机窗口：登录后记录操作，并持续写出 token 估算。"""

from __future__ import annotations

import argparse
import ctypes
import os
import queue
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

from token_meter.protocol import PROTOCOL_ID, TokenEngine
from token_meter.startup import ensure_default_startup, set_startup, shortcut_path
from token_meter.store import SessionStore, render_report, write_latest
from token_meter.win_input import QUEUE_MAX, WinListener, check_hooks, foreground_window

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
ERROR_ALREADY_EXISTS = 183


def data_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "TokenMeter"


def _write_crash(text: str) -> None:
    try:
        root = data_root()
        root.mkdir(parents=True, exist_ok=True)
        (root / "crash.txt").write_text(text, encoding="utf-8")
    except OSError:
        pass


def _acquire_single_instance():
    kernel32.SetLastError(0)
    handle = kernel32.CreateMutexW(None, False, "Local\\TokenMeterP0")
    if not handle:
        raise RuntimeError("无法创建单实例互斥量")
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(handle)
        user32.MessageBoxW(None, "操作 Token 计量已经在运行。", "操作 Token 计量", 0x40)
        return None
    return handle


class MeterApp:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.engine = TokenEngine()
        self.events: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
        self.listener: WinListener | None = None
        self.recording = False
        self.alive = True
        self.dropped_paused = 0
        self.hook_error = ""
        self.started_at = datetime.now().astimezone().isoformat(timespec="seconds")
        self.session_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        root_dir = data_root()
        self.store = SessionStore(root_dir / "sessions" / self.session_id)
        self.data_root = root_dir
        self.autostart = "unknown"
        self._last_report = 0.0
        self._tick_error = ""
        self.store.append(
            {
                "record": "session_start",
                "protocol": PROTOCOL_ID,
                "started_at": self.started_at,
            }
        )
        self.root = tk.Tk()
        self.root.title("操作 Token 计量")
        self.root.geometry("460x640+80+80")
        self.root.minsize(420, 560)
        self._build()
        self.root.protocol("WM_DELETE_WINDOW", self._hide)
        self._start_listener()
        self._write_report(force=True)
        self.root.after(200, self._tick)

    def _build(self) -> None:
        tk = self.tk
        ttk = self.ttk
        style = ttk.Style()
        style.configure(".", font=("Microsoft YaHei UI", 10))
        style.configure("Headline.TLabel", font=("Microsoft YaHei UI", 28))
        style.configure("Quiet.TLabel", font=("Microsoft YaHei UI", 9), foreground="#444444")
        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill=tk.BOTH, expand=True)
        ttk.Label(frame, text="操作 Token 计量").pack(anchor=tk.W)
        self.status = tk.StringVar(value="正在启动")
        ttk.Label(frame, textvariable=self.status).pack(anchor=tk.W, pady=(4, 8))
        self.headline = tk.StringVar(value="0")
        ttk.Label(frame, textvariable=self.headline, style="Headline.TLabel").pack(anchor=tk.W)
        ttk.Label(frame, text="文字协议主估算（token）", style="Quiet.TLabel").pack(anchor=tk.W)
        self.detail = tk.StringVar(value="")
        ttk.Label(frame, textvariable=self.detail, justify=tk.LEFT).pack(anchor=tk.W, pady=(12, 8))
        note = (
            "这是假设：如果这些操作改由一个文字版电脑代理来做，按协议 "
            f"{PROTOCOL_ID} 大约要多少 token。它读不到 Cursor 或网页里的真实账单，"
            "也不含截图 token。不记录按键内容、剪贴板和点击坐标。"
            "关掉窗口只会藏起来，记录继续。停止请按「停止并退出」。"
        )
        tk.Message(frame, text=note, width=410, font=("Microsoft YaHei UI", 9)).pack(anchor=tk.W)
        buttons = ttk.Frame(frame)
        buttons.pack(anchor=tk.W, pady=(12, 6))
        self.pause_button = ttk.Button(buttons, text="暂停", command=self._toggle_pause)
        self.pause_button.pack(side=tk.LEFT)
        ttk.Button(buttons, text="打开报告", command=self._open_report).pack(side=tk.LEFT, padx=8)
        ttk.Button(buttons, text="停止并退出", command=self._shutdown).pack(side=tk.LEFT)
        self.autostart_label = tk.StringVar(value="登录自启：正在检查")
        ttk.Label(frame, textvariable=self.autostart_label, style="Quiet.TLabel").pack(anchor=tk.W, pady=(8, 0))
        self.autostart_button = ttk.Button(frame, text="取消登录自启", command=self._toggle_startup)
        self.autostart_button.pack(anchor=tk.W, pady=(4, 0))

    def _start_listener(self) -> None:
        try:
            self.listener = WinListener(self.events)
            self.listener.start()
            self.recording = True
            self.status.set("记录中。从这次登录后的启动开始，空闲时 token 不增加。")
        except Exception as exc:
            self.recording = False
            self.hook_error = str(exc)
            self.status.set(f"没有开始记录：{exc}")

    def _toggle_pause(self) -> None:
        if self.hook_error and not self.recording:
            self._start_listener()
            return
        if self.recording:
            self._persist(self.engine.flush())
            self._stop_listener()
            self.recording = False
            self.pause_button.configure(text="继续")
            self.status.set("已暂停。暂停时不记录。")
            self._write_report(force=True)
            return
        self._drain_ignored()
        try:
            self.listener = WinListener(self.events)
            self.listener.start()
        except Exception as exc:
            self.hook_error = str(exc)
            self.status.set(f"继续失败：{exc}")
            return
        self.engine.current_app = None
        self.recording = True
        self.pause_button.configure(text="暂停")
        self.status.set("记录中。从这次登录后的启动开始，空闲时 token 不增加。")

    def _stop_listener(self) -> None:
        listener = self.listener
        if listener is None:
            return
        listener.stop()
        self.dropped_paused += 0
        self.listener = listener

    def _drain_ignored(self) -> None:
        while True:
            try:
                self.events.get_nowait()
            except queue.Empty:
                return
            self.dropped_paused += 1

    def _toggle_startup(self) -> None:
        try:
            enabled = not shortcut_path().exists()
            state = set_startup(enabled, self.data_root)
        except Exception as exc:
            self.autostart_label.set(f"登录自启没有改成：{exc}")
            return
        self.autostart = state
        self._show_autostart()

    def _show_autostart(self) -> None:
        if self.autostart == "on":
            self.autostart_label.set("登录自启：已设置。下次登录会打开这个窗口。")
            self.autostart_button.configure(text="取消登录自启")
        else:
            self.autostart_label.set("登录自启：已关闭。")
            self.autostart_button.configure(text="恢复登录自启")

    def _tick(self) -> None:
        if not self.alive:
            return
        try:
            now = time.monotonic()
            actions = self._collect(now)
            self._persist(actions)
            wrote = self._write_report(force=bool(actions) or (now - self._last_report) >= 3)
            if wrote:
                self._last_report = now
            self._refresh()
        except Exception:
            if not self._tick_error:
                self._tick_error = traceback.format_exc()
                _write_crash(self._tick_error)
                self.status.set("记录循环出错，详情在 crash.txt。窗口先留着。")
        if self.alive:
            self.root.after(200, self._tick)

    def _collect(self, now: float) -> list[dict]:
        actions: list[dict] = []
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                break
            if not self.recording:
                self.dropped_paused += 1
                continue
            kind = item[0]
            if kind == "char":
                actions += self.engine.note_char(float(item[1]))
            elif kind == "hotkey":
                actions += self.engine.note_hotkey(str(item[1]), float(item[2]))
            elif kind == "click":
                actions += self.engine.note_click(str(item[1]), float(item[2]))
            elif kind == "scroll":
                actions += self.engine.note_scroll(str(item[1]), float(item[2]))
        if self.recording:
            app_name, title = foreground_window()
            actions += self.engine.note_foreground(app_name, title, now)
            actions += self.engine.poll(now)
        return actions

    def _persist(self, actions: list[dict]) -> None:
        stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
        for action in actions:
            record = dict(action)
            record["ts"] = stamp
            self.store.append(record)

    def _payload(self) -> dict:
        payload = self.engine.snapshot()
        listener_dropped = self.listener.dropped if self.listener is not None else 0
        payload.update(
            {
                "started_at": self.started_at,
                "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "session_dir": str(self.store.directory),
                "actions_path": str(self.store.actions_path),
                "dropped_while_paused": self.dropped_paused,
                "dropped_queue": listener_dropped,
                "recording": self.recording,
                "hook_error": self.hook_error,
            }
        )
        return payload

    def _write_report(self, force: bool) -> bool:
        if not force:
            return False
        payload = self._payload()
        text = render_report(payload)
        self.store.write_report(payload, text)
        write_latest(self.data_root, payload, text)
        return True

    def _refresh(self) -> None:
        snap = self.engine.snapshot()
        self.headline.set(f"{snap['headline_tokens']:,}")
        kinds = "、".join(f"{name} {count}" for name, count in sorted(snap["by_kind"].items()))
        self.detail.set(
            f"动作轮数：{snap['turns']}\n"
            f"输入 token（每轮都带系统提示）：{snap['input_tokens_resend_system']:,}\n"
            f"输入 token（系统提示只计一次）：{snap['input_tokens_system_once']:,}\n"
            f"输出 token：{snap['output_tokens_low']:,} – {snap['output_tokens_high']:,}\n"
            f"对照估算：{snap['alternate_tokens']:,}\n"
            f"分动作：{kinds or '还没有'}"
        )

    def _open_report(self) -> None:
        self._write_report(force=True)
        os.startfile(self.store.report_txt)  # noqa: S606 - 用户按钮打开本机报告

    def _hide(self) -> None:
        self.root.iconify()
        self.status.set("窗口已藏到任务栏，记录仍在继续。")

    def _shutdown(self) -> None:
        if not self.alive:
            return
        self.alive = False
        try:
            actions = self.engine.flush()
            if self.recording:
                now = time.monotonic()
                app_name, title = foreground_window()
                actions += self.engine.note_foreground(app_name, title, now)
                actions += self.engine.poll(now)
                actions += self.engine.flush()
            self._persist(actions)
            self.store.append(
                {
                    "record": "session_end",
                    "ended_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                }
            )
            self._write_report(force=True)
        finally:
            if self.listener is not None:
                self.listener.stop()
            self.store.close()
            self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="记录本机操作并估算文字代理 token")
    parser.add_argument("--check-hooks", action="store_true", help="安装并卸下键鼠钩子，不记录")
    parser.add_argument("--install-startup", action="store_true")
    parser.add_argument("--remove-startup", action="store_true")
    args = parser.parse_args(argv)
    if args.check_hooks:
        print(check_hooks())
        return 0
    if args.install_startup:
        print(set_startup(True, data_root()))
        return 0
    if args.remove_startup:
        print(set_startup(False, data_root()))
        return 0
    try:
        state = ensure_default_startup(data_root())
    except Exception as exc:
        state = "off"
        _write_crash(traceback.format_exc())
        startup_error = str(exc)
    else:
        startup_error = ""
    handle = _acquire_single_instance()
    if handle is None:
        return 0
    try:
        app = MeterApp()
        app.autostart = state
        if startup_error:
            app.autostart_label.set(f"登录自启没有写成：{startup_error}")
        else:
            app._show_autostart()
        app.run()
    except Exception:
        _write_crash(traceback.format_exc())
        raise
    finally:
        kernel32.CloseHandle(handle)
    return 0


kernel32.SetLastError.argtypes = [ctypes.c_ulong]
kernel32.SetLastError.restype = None
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = ctypes.c_bool
user32.MessageBoxW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
user32.MessageBoxW.restype = ctypes.c_int


if __name__ == "__main__":
    raise SystemExit(main())
