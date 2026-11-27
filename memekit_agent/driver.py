

from __future__ import annotations

import json
import subprocess
from typing import Any

from .device import AgentError, bin_root, list_devices

ANDROID_VIDS = ("18D1", "2717", "05C6", "04E8", "0BB4", "12D1", "22B8", "1004", "2A45", "2D95")

DRIVERS: dict[str, dict[str, str]] = {
    "fastboot": {"file": "fastboot_driver_64.exe", "label": "Fastboot 通用驱动",
                 "note": "Fastboot/ADB 通用 USB 驱动，优先安装这个"},
    "oppo": {"file": "Oppo USB Driver Setup V4.0.1.6.exe", "label": "OPPO USB 驱动",
             "note": "OPPO/一加/真我 专用"},
    "qualcomm": {"file": "Qualcomm USB Driver V1.0.exe", "label": "高通 USB 驱动",
                 "note": "高通芯片 EDL/9008 模式用"},
}

def _platform_note() -> dict[str, Any] | None:
    return None

def _ps(script: str, timeout: int = 25) -> str:
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", timeout=timeout,
        )
        return p.stdout or ""
    except Exception:
        return ""

def status() -> dict[str, Any]:

    note = _platform_note()
    if note:
        return note

    bd = bin_root()
    available = []
    for key, d in DRIVERS.items():
        p = (bd / d["file"]) if bd else None
        available.append({"key": key, "label": d["label"], "file": d["file"],
                          "available": bool(p and p.exists()),
                          "path": str(p) if p else ""})

    pattern = "|".join(ANDROID_VIDS)
    raw = _ps(
        "Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | "
        f"Where-Object {{ $_.InstanceId -match 'VID_({pattern})' }} | "
        "Select-Object FriendlyName,Status,Class,InstanceId | ConvertTo-Json -Compress"
    )
    devices: list[dict[str, Any]] = []
    if raw.strip():
        try:
            parsed = json.loads(raw.strip())
            devices = parsed if isinstance(parsed, list) else [parsed]
        except json.JSONDecodeError:
            devices = []

    try:
        visible = list_devices()["devices"]
    except AgentError:
        visible = []

    if devices and not visible:
        diagnosis = "DRIVER_MISSING"
        hint = "系统能看到 Android USB 设备但 adb/fastboot 都不识别 → 先装 Fastboot 通用驱动"
    elif not devices and not visible:
        diagnosis = "NO_DEVICE"
        hint = "系统里没有任何 Android USB 设备 → 检查数据线（很多线只能充电）、USB 口、手机是否已插上"
    elif visible:
        diagnosis = "DEVICE_VISIBLE"
        hint = "设备已被系统识别"
    else:
        diagnosis = "UNKNOWN"
        hint = "状态不明确，可尝试重新插拔后再查"

    problem = [d for d in devices if str(d.get("Status", "")).lower() not in ("ok", "unknown")]

    return {
        "platform": "windows",
        "driver_required": diagnosis == "DRIVER_MISSING",
        "diagnosis": diagnosis,
        "hint": hint,
        "android_usb_devices": devices,
        "problem_devices": problem,
        "adb_fastboot_devices": visible,
        "drivers": available,
    }

def install(which: str = "auto", timeout: int = 600) -> dict[str, Any]:

    note = _platform_note()
    if note:
        raise AgentError("DRIVER_NOT_REQUIRED", note["note"],
                         "该平台无需安装驱动，直接重试设备检测即可")

    bd = bin_root()
    if not bd:
        raise AgentError("TOOL_MISSING", "找不到 bin 目录", "把 bin/ 放到项目根目录下")

    keys = list(DRIVERS) if which == "auto" else [which]
    if which != "auto" and which not in DRIVERS:
        raise AgentError("BAD_DRIVER", f"未知驱动 {which}", f"可选：auto, {', '.join(DRIVERS)}")

    for key in keys:
        exe = bd / DRIVERS[key]["file"]
        if not exe.exists():
            continue

        script = (f"$p = Start-Process -FilePath '{exe}' -Verb RunAs -PassThru -Wait; "
                  f"exit $p.ExitCode")
        try:
            p = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"installed": False, "driver": key,
                    "code": "INSTALL_TIMEOUT",
                    "note": "安装向导超时，安装结果未确认"}
        if p.returncode == 0:
            return {"installed": True, "driver": key, "label": DRIVERS[key]["label"],
                    "note": "安装程序已正常退出；需要重新插拔设备后驱动才生效"}
        return {"installed": False, "driver": key, "exit_code": p.returncode,
                "output": (p.stdout or "").strip()[:400],
                "note": "用户可能取消了 UAC 授权，或安装程序返回错误"}

    raise AgentError("DRIVER_FILE_MISSING", "bin/ 下没有可用的驱动安装包",
                     "需要自备：" + ", ".join(d["file"] for d in DRIVERS.values()))
