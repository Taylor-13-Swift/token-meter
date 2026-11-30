"""把动作流水和报告写到本机。报告用临时文件替换，避免写出半份。"""

from __future__ import annotations

import json
import os
from pathlib import Path


class SessionStore:
    def __init__(self, directory: Path):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.actions_path = self.directory / "actions.jsonl"
        self.report_json = self.directory / "report.json"
        self.report_txt = self.directory / "report.txt"
        self._actions = self.actions_path.open("a", encoding="utf-8")

    def append(self, record: dict) -> None:
        self._actions.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._actions.flush()

    def write_report(self, payload: dict, text: str) -> None:
        _atomic_text(self.report_json, json.dumps(payload, ensure_ascii=False, indent=2))
        _atomic_text(self.report_txt, text)

    def close(self) -> None:
        self._actions.close()


def write_latest(root: Path, payload: dict, text: str) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _atomic_text(root / "latest_report.json", json.dumps(payload, ensure_ascii=False, indent=2))
    _atomic_text(root / "latest_report.txt", text)


def render_report(payload: dict) -> str:
    by_kind = payload.get("by_kind") or {}
    kind_line = "、".join(f"{name} {count}" for name, count in sorted(by_kind.items())) or "还没有"
    assumptions = payload.get("assumptions") or []
    assumption_lines = "\n".join(f"{i}. {line}" for i, line in enumerate(assumptions, 1))
    cal = payload.get("calibration") or {}
    return (
        f"协议: {payload['protocol']}\n"
        f"估计器: {payload['estimator']}\n"
        "这不是模型 API 的真实账单，也读不到 Cursor 或网页里的用量。\n"
        "\n"
        f"会话开始: {payload.get('started_at', '')}\n"
        f"最近写入: {payload.get('updated_at', '')}\n"
        f"会话目录: {payload.get('session_dir', '')}\n"
        f"动作记录: {payload.get('actions_path', '')}\n"
        "\n"
        f"动作轮数: {payload['turns']}\n"
        f"文字协议主估算: {payload['headline_tokens']} token\n"
        f"  定义: {payload['headline_definition']}\n"
        f"对照估算: {payload['alternate_tokens']} token\n"
        f"  定义: {payload['alternate_definition']}\n"
        "\n"
        f"系统提示 token（单次）: {payload['system_tokens_once']}\n"
        f"输入 token（每轮重发系统提示）: {payload['input_tokens_resend_system']}\n"
        f"输入 token（系统提示只计一次）: {payload['input_tokens_system_once']}\n"
        f"输出 token 下界: {payload['output_tokens_low']}\n"
        f"输出 token 上界: {payload['output_tokens_high']}\n"
        f"分动作轮数: {kind_line}\n"
        f"暂停期间丢掉的事件: {payload.get('dropped_while_paused', 0)}\n"
        f"队列满丢掉的事件: {payload.get('dropped_queue', 0)}\n"
        "\n"
        "假设（改任何一条，就不能和这张表比）:\n"
        f"{assumption_lines}\n"
        "\n"
        "估计器自检（应分别为 1、2、2）:\n"
        f"  abcd -> {cal.get('abcd')}\n"
        f"  abcde -> {cal.get('abcde')}\n"
        f"  中 -> {cal.get('cjk')}\n"
        f"系统提示 token 自检: {cal.get('system_prompt')}\n"
        "\n"
        "系统提示原文:\n"
        f"{payload.get('system_prompt', '')}\n"
    )


def _atomic_text(path: Path, text: str) -> None:
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    os.replace(temp, path)
