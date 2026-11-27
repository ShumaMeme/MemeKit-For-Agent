

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import paths

class AgentError(RuntimeError):

    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            d["hint"] = self.hint
        return d

def project_root() -> Path:

    return paths.install_root()

def _bin_candidates() -> list[Path]:

    candidates = []
    env = os.environ.get("MEMEKIT_BIN")
    if env:
        candidates.append(Path(env).expanduser())
    if paths.is_frozen():

        candidates.append(paths.resource_root() / "bin")

        candidates.append(Path(sys.executable).resolve().parent / "bin")
        for p in sys.path:
            if p:
                candidates.append(Path(p) / "bin")
    candidates.append(paths.install_root() / "bin")
    candidates.append(paths.install_root().parent / "bin")

    seen: set[str] = set()
    out: list[Path] = []
    for c in candidates:
        k = str(c)
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out

def _platform_subdirs() -> tuple[str, ...]:
    return ("",)

def bin_dir() -> Path | None:

    for c in _bin_candidates():
        if (c / exe("adb")).exists():
            return c
        for sub in _platform_subdirs():
            if sub and (c / sub / exe("adb")).exists():
                return c / sub
    return None

def bin_root() -> Path | None:

    for c in _bin_candidates():
        if (c / "root_managers").is_dir():
            return c
    for c in _bin_candidates():
        if (c / exe("adb")).exists():
            return c
        for sub in _platform_subdirs():
            if sub and (c / sub / exe("adb")).exists():
                return c
    return None

def exe(name: str) -> str:
    return f"{name}.exe"

def which(name: str) -> str | None:
    d = bin_dir()
    if d and (d / exe(name)).exists():
        return str(d / exe(name))
    return shutil.which(name)

def run(args: list[str], timeout: int = 20) -> tuple[int, str]:

    try:
        p = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return p.returncode, (p.stdout or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except FileNotFoundError:
        return 127, f"not found: {args[0]}"
    except Exception as e:
        return 1, str(e)

def adb(*args: str, timeout: int = 20) -> tuple[int, str]:
    a = which("adb")
    if not a:
        raise AgentError(
            "TOOL_MISSING",
            "找不到 adb 可执行文件",
            "把 platform-tools 放到安装目录的 bin/ 下，或设置环境变量 MEMEKIT_BIN",
        )
    return run([a, *args], timeout=timeout)

def fastboot(*args: str, timeout: int = 60) -> tuple[int, str]:
    f = which("fastboot")
    if not f:
        raise AgentError("TOOL_MISSING", "找不到 fastboot 可执行文件",
                         "把 platform-tools 放到安装目录的 bin/ 下")
    return run([f, *args], timeout=timeout)

def list_devices() -> dict[str, Any]:

    devices: list[dict[str, str]] = []

    code, out = adb("devices", "-l", timeout=15)
    if code == 127:
        raise AgentError("TOOL_MISSING", "adb 不可用", "检查 bin/ 目录")
    for line in out.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        parts = line.split()
        serial, state = parts[0], (parts[1] if len(parts) > 1 else "unknown")
        mode = {
            "device": "system",
            "sideload": "sideload",
            "recovery": "recovery",
            "unauthorized": "unauthorized",
            "offline": "offline",
        }.get(state, state)
        item = {"serial": serial, "mode": mode, "transport": "adb"}
        for token in parts[2:]:
            if ":" in token:
                k, _, v = token.partition(":")
                item[k] = v
        devices.append(item)

    try:
        code, out = fastboot("devices", timeout=10)
    except AgentError:
        code, out = 127, ""
    if code == 0:
        for line in out.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] in ("fastboot", "fastbootd"):
                devices.append({
                    "serial": parts[0],
                    "mode": "fastbootd" if parts[1] == "fastbootd" else "bootloader",
                    "transport": "fastboot",
                })

    ready = [d for d in devices if d["mode"] in ("system", "sideload")]
    return {"devices": devices, "count": len(devices), "ready_for_patch": len(ready) == 1}

def pick_serial(serial: str = "") -> dict[str, Any]:

    info = list_devices()
    devices = info["devices"]
    if serial:
        for d in devices:
            if d["serial"] == serial:
                return d
        raise AgentError("DEVICE_NOT_FOUND", f"没有找到序列号为 {serial} 的设备",
                         "先运行 memekit devices 看当前设备列表")

    if not devices:
        raise AgentError("DEVICE_NOT_FOUND", "没有检测到任何设备",
                         "检查 USB 线/驱动，手机上打开「USB调试」并允许本机授权")

    ready = [d for d in devices if d["mode"] in ("system", "sideload")]
    if len(ready) > 1:
        serials = ", ".join(d["serial"] for d in ready)
        raise AgentError("MULTIPLE_DEVICES", f"检测到多台可用设备：{serials}",
                         "必须用 --serial 明确指定要操作哪一台，绝不能猜")
    if not ready:
        return devices[0]
    return ready[0]

def require_mode(device: dict[str, Any], *modes: str) -> dict[str, Any]:
    if device.get("mode") not in modes:
        raise AgentError(
            "WRONG_MODE",
            f"设备当前模式是 {device.get('mode')}，该操作需要 {'/'.join(modes)} 模式",
            "可按需先执行 memekit reboot --to bootloader",
        )
    return device
