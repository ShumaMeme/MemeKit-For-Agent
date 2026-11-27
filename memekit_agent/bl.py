

from __future__ import annotations

from typing import Any

from .device import AgentError, adb, fastboot, pick_serial, require_mode
from .output import progress

UNLOCK_METHODS: dict[str, list[str]] = {
    "auto": ["flashing unlock", "oem unlock", "oem unlock-go", "flashing unlock_critical"],
    "flashing": ["flashing unlock"],
    "oem": ["oem unlock", "oem unlock-go"],
}

def parse_prop_bool(text: str) -> bool | None:

    t = (text or "").strip().lower()
    if t in ("1", "true", "yes"):
        return True
    if t in ("0", "false", "no"):
        return False
    return None

def _parse_bool(text: str) -> bool | None:
    t = (text or "").strip().lower()
    if not t:
        return None
    if t in ("yes", "true", "1", "unlocked"):
        return True
    if t in ("no", "false", "0", "locked"):
        return False
    return None

def status(serial: str = "") -> dict[str, Any]:

    dev = pick_serial(serial)
    sid = dev["serial"]
    mode = dev["mode"]
    out: dict[str, Any] = {"serial": sid, "mode": mode, "source": "", "warnings": []}

    if mode in ("bootloader", "fastbootd"):
        out["source"] = "fastboot getvar unlocked"
        code, text = fastboot("-s", sid, "getvar", "unlocked", timeout=15)
        unlocked = _parse_bool(text.split("unlocked:")[-1].strip() if "unlocked:" in text else "")
        if unlocked is None:

            c2, t2 = fastboot("-s", sid, "oem", "device-info", timeout=15)
            if "Device unlocked: true" in t2:
                unlocked = True
            elif "Device unlocked: false" in t2:
                unlocked = False
        out["unlocked"] = unlocked
        out["raw"] = text.strip()[:500]
        return out

    require_mode(dev, "system")
    out["source"] = "getprop"

    def prop(key: str) -> str:
        c, v = adb("-s", sid, "shell", "getprop", key, timeout=10)
        return v.strip() if c == 0 else ""

    flash_locked = prop("ro.boot.flash.locked")
    vb = prop("ro.boot.verifiedbootstate")
    out["flash_locked"] = flash_locked
    out["verified_boot"] = vb
    out["oem_unlock_supported"] = parse_prop_bool(prop("ro.oem_unlock_supported"))
    out["oem_unlock_allowed"] = parse_prop_bool(prop("sys.oem_unlock_allowed"))

    if flash_locked == "0":
        out["unlocked"] = True
    elif vb in ("orange", "yellow"):
        out["unlocked"] = True
    elif flash_locked == "1":
        out["unlocked"] = False
    else:
        out["unlocked"] = None

    if out["unlocked"] is None:
        out["warnings"].append("无法从系统内判定锁状态，建议重启到 bootloader 用 getvar 确认")
    if out["unlocked"] is False:
        if out["oem_unlock_supported"] is False:
            out["warnings"].append("该机型不支持官方解锁（运营商定制机常见），只能走第三方方案")
        if out["oem_unlock_supported"] and out["oem_unlock_allowed"] is False:
            out["warnings"].append("开发者选项里的「OEM 解锁」开关未打开，解锁命令会直接失败")
        if out["oem_unlock_supported"] is None or out["oem_unlock_allowed"] is None:

            out["warnings"].append(
                "系统未暴露 ro.oem_unlock_supported / sys.oem_unlock_allowed，"
                "OEM 解锁前置条件无法自动判定（ColorOS 等机型常见）")
    return out

def unlock(serial: str = "", method: str = "auto", timeout: int = 90,
           reboot_on_fail: bool = False) -> dict[str, Any]:

    dev = pick_serial(serial)
    sid = dev["serial"]
    if dev["mode"] not in ("bootloader", "fastbootd"):
        raise AgentError(
            "WRONG_MODE",
            f"解锁需要在 Bootloader 模式，当前是 {dev['mode']}",
            "先执行 memekit reboot --to bootloader --yes，等待约 10 秒后重新执行解锁",
        )

    already = status(sid)
    if already.get("unlocked") is True:
        return {"serial": sid, "already_unlocked": True, "attempts": []}

    methods = UNLOCK_METHODS.get(method)
    if methods is None:
        raise AgentError("BAD_METHOD", f"未知解锁方式 {method}", f"可选：{', '.join(UNLOCK_METHODS)}")

    attempts: list[dict[str, Any]] = []
    for cmd in methods:
        parts = cmd.split()
        attempts.append({"command": f"fastboot {' '.join(parts)}", "status": "running"})

        progress("user_action_required", "设备端解锁确认待完成",
                 action="confirm_unlock_on_device",
                 command=f"fastboot {' '.join(parts)}",
                 timeout_sec=timeout, blocking=True)
        code, text = fastboot("-s", sid, *parts, timeout=timeout)
        low = (text or "").lower()
        attempts[-1]["output"] = (text or "").strip()[:800]
        ok = code == 0 and "failed" not in low and "error" not in low
        attempts[-1]["status"] = "ok" if ok else "failed"
        if code == 124:

            attempts[-1]["timed_out"] = True
            break
        if not ok and _is_definitive(low):

            attempts[-1]["definitive"] = True
            break
        if ok:

            after: dict[str, Any] = {}
            after_unlocked: bool | None = None
            try:
                after = status(sid)
                after_unlocked = after.get("unlocked")
            except AgentError as e:
                attempts[-1]["verify_error"] = e.code

            attempts[-1]["verified_unlocked"] = after_unlocked
            if after_unlocked is True:
                return {"serial": sid, "already_unlocked": False, "attempts": attempts,
                        "unlocked": True, "verified": True}
            if after_unlocked is False:

                attempts[-1]["status"] = "sent_but_not_confirmed"
                continue

            return {"serial": sid, "already_unlocked": False, "attempts": attempts,
                    "unlocked": True, "verified": False,
                    "device_left_fastboot": True}

    err = _classify_failure(attempts)
    result: dict[str, Any] = {
        "serial": sid, "unlocked": False, "attempts": attempts,
        "code": err[0], "hint": err[1],
    }
    if reboot_on_fail:

        code, text = fastboot("-s", sid, "reboot", timeout=20)
        result["rebooted_to_system"] = (code == 0)
        result["reboot_output"] = text.strip()[:200]
    return result

def _is_definitive(output: str) -> bool:

    markers = ("not allowed", "device is locked", "unlock is forbidden",
               "permission denied", "operation not permitted")
    return any(m in output for m in markers)

def _classify_failure(attempts: list[dict[str, Any]]) -> tuple[str, str]:

    joined = " ".join(a.get("output", "") for a in attempts).lower()
    if "not allowed" in joined or "oem unlock is not allowed" in joined:
        return ("OEM_UNLOCK_DISABLED", "厂商拒绝解锁（OEM 解锁未放行）")
    if "unlock is not allowed" in joined or "device is locked" in joined:
        return ("OEM_UNLOCK_DISABLED", "厂商侧未放行解锁（设备仍处于锁定状态）")
    if "timeout" in joined or any(a["status"] == "sent_but_not_confirmed" for a in attempts):
        return ("UNLOCK_NOT_CONFIRMED", "命令已发送但设备端未确认，或等待超时")
    if "critical" in joined:
        return ("UNLOCK_CRITICAL_FAILED", "unlock_critical 被拒绝，部分分区仍处于锁定状态")
    return ("UNLOCK_FAILED", "所有解锁命令均失败")

def recover(serial: str = "") -> dict[str, Any]:

    dev = pick_serial(serial)
    sid = dev["serial"]
    if dev["mode"] in ("bootloader", "fastbootd"):
        code, text = fastboot("-s", sid, "reboot", timeout=20)
    elif dev["mode"] == "system":
        return {"serial": sid, "recovered": True, "note": "设备已在系统中，无需恢复"}
    else:
        raise AgentError("WRONG_MODE", f"当前模式 {dev['mode']} 无法用 fastboot 重启",
                         "mode_unsupported_for_fastboot_reboot")

    import time
    for _ in range(20):
        time.sleep(2)
        try:
            after = pick_serial(sid)
            if after["mode"] == "system":
                return {"serial": sid, "recovered": True, "mode": "system"}
        except AgentError:
            continue
    return {"serial": sid, "recovered": False,
            "note": "已发送重启命令但 40 秒内未回到系统，可能仍在开机或需要手动检查"}
