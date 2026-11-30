"""当前用户的登录自启快捷方式。不写系统服务，也不要求管理员。"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def pythonw_path() -> Path:
    candidate = Path(sys.executable).with_name("pythonw.exe")
    if candidate.exists():
        return candidate
    return Path(sys.executable)


def project_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def shortcut_path() -> Path:
    appdata = os.environ.get("APPDATA")
    if not appdata:
        raise RuntimeError("找不到 APPDATA，无法设置登录自启")
    return (
        Path(appdata)
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
        / "TokenMeter.lnk"
    )


def disabled_marker(data_root: Path) -> Path:
    return data_root / "autostart.disabled"


def install_shortcut() -> Path:
    link = shortcut_path()
    link.parent.mkdir(parents=True, exist_ok=True)
    workdir = project_dir()
    target = pythonw_path()
    script = (
        "$shell = New-Object -ComObject WScript.Shell\n"
        f"$sc = $shell.CreateShortcut('{_ps(link)}')\n"
        f"$sc.TargetPath = '{_ps(target)}'\n"
        "$sc.Arguments = '-m token_meter'\n"
        f"$sc.WorkingDirectory = '{_ps(workdir)}'\n"
        "$sc.WindowStyle = 1\n"
        "$sc.Description = '操作 Token 计量'\n"
        "$sc.Save()\n"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if completed.returncode != 0 or not link.exists():
        detail = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(f"登录自启没有写成：{detail}")
    return link


def remove_shortcut() -> None:
    shortcut_path().unlink(missing_ok=True)


def ensure_default_startup(data_root: Path) -> str:
    """第一次运行时安装登录自启。用户关掉之后不再自动装回去。"""
    if disabled_marker(data_root).exists():
        return "off"
    if shortcut_path().exists():
        return "on"
    install_shortcut()
    return "on"


def set_startup(enabled: bool, data_root: Path) -> str:
    marker = disabled_marker(data_root)
    data_root.mkdir(parents=True, exist_ok=True)
    if enabled:
        marker.unlink(missing_ok=True)
        install_shortcut()
        return "on"
    remove_shortcut()
    marker.write_text("用户关闭了登录自启\n", encoding="utf-8")
    return "off"


def _ps(path: Path) -> str:
    return str(path).replace("'", "''")
