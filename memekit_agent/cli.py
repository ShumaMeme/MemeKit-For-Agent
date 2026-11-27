

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path
from typing import Any

from . import bl, driver, human, image, payload
from .device import (AgentError, adb, bin_dir, bin_root, list_devices, pick_serial,
                     project_root, require_mode, run, which)
from .paths import install_root, is_frozen, project_dir, work_root
from .output import emit, fail, ok, progress

MANAGERS: dict[str, dict[str, str]] = {
    "magisk": {"apk": "Magisk.apk", "pkg": "com.topjohnwu.magisk", "label": "Magisk"},
    "magisk-alpha": {"apk": "Magisk-Alpha.apk", "pkg": "io.github.vvb2060.magisk", "label": "Magisk Alpha"},
    "kernelsu": {"apk": "KernelSU.apk", "pkg": "me.weishu.kernelsu", "label": "KernelSU"},
    "sukisu": {"apk": "Sukisu-Ultra.apk", "pkg": "com.sukisu.ultra", "label": "Sukisu Ultra"},
    "apatch": {"apk": "APatch.apk", "pkg": "me.bmax.apatch", "label": "APatch"},
}

def cmd_doctor(_: argparse.Namespace) -> int:

    checks: list[dict[str, Any]] = []

    adb_path = which("adb")
    checks.append({"name": "adb", "ok": bool(adb_path), "detail": adb_path or "未找到"})
    fb_path = which("fastboot")
    checks.append({"name": "fastboot", "ok": bool(fb_path), "detail": fb_path or "未找到"})

    bd = bin_dir()
    checks.append({"name": "bin_dir", "ok": bool(bd), "detail": str(bd) if bd else "未找到"})

    pd = project_dir()
    try:
        from app.logic.boot_patch import BootPatchLogic
        where = f"可用：{pd}" if pd else "已编译进程序（Nuitka），磁盘上没有 app/ 正常"
        checks.append({"name": "patch_logic", "ok": True, "detail": where})
    except Exception as e:
        checks.append({"name": "patch_logic", "ok": False,
                       "detail": f"{type(e).__name__}: {e}",
                       "fix": "app/ 不在搜索路径中；可设置 MEMEKIT_PROJECT"})

    br = bin_root()
    root_mgr_dir = (br / "root_managers") if br else None
    missing = [m["apk"] for m in MANAGERS.values()
               if not (root_mgr_dir and (root_mgr_dir / m["apk"]).exists())]
    checks.append({"name": "root_managers", "ok": not missing,
                   "detail": "全部就绪" if not missing else "缺少：" + ", ".join(missing),
                   "missing": missing,
                   "expected_dir": str(root_mgr_dir) if root_mgr_dir else None})

    root = project_root()
    path_warn = ""
    if any(ord(ch) > 127 for ch in str(root)):
        path_warn = (f"安装路径含非 ASCII 字符：{root}；"
                     "adb / fastboot / payload 在此类路径下偶发失败")
    elif " " in str(root):
        path_warn = f"安装路径含空格：{root}；子进程传参可能被截断"
    checks.append({"name": "install_path", "ok": not path_warn, "detail": str(root),
                   "warn_only": True, "fix": path_warn})

    if is_frozen():
        install_dir = str(install_root())
        in_path = any(_same_path(p, install_dir)
                      for p in os.environ.get("PATH", "").split(os.pathsep) if p)
        checks.append({"name": "on_path", "ok": in_path, "detail": install_dir,
                       "warn_only": True, "fix": "" if in_path else "安装目录不在 PATH 中"})

    try:
        dstat = driver.status()
        checks.append({
            "name": "usb_driver",
            "ok": not dstat.get("driver_required", False),
            "detail": dstat.get("note") or f"{dstat.get('diagnosis')}: {dstat.get('hint')}",
            "diagnosis": dstat.get("diagnosis"),
        })
        devices = dstat.get("adb_fastboot_devices")
        if devices is None:
            try:
                devices = list_devices()["devices"]
            except AgentError:
                devices = []
    except AgentError as e:
        checks.append({"name": "usb_driver", "ok": False, "detail": e.message})
        devices = []

    locked = [c for c in checks if not c["ok"] and not c.get("warn_only")]
    warns = [f"{c['name']}: {c['detail']}。{c.get('fix')}" for c in checks
             if not c["ok"] and c.get("warn_only")]
    return emit({"ok": not locked, "code": "OK" if not locked else "ENV_INCOMPLETE",
                 "data": {"checks": checks, "devices": devices},
                 "warnings": warns + [f"{c['name']}: {c['detail']}" for c in locked]},
                0 if not locked else 1)

def cmd_devices(_: argparse.Namespace) -> int:
    return ok(list_devices())

def cmd_info(ns: argparse.Namespace) -> int:
    dev = pick_serial(ns.serial)
    serial = dev["serial"]
    require_mode(dev, "system")

    props = {
        "brand": "ro.product.brand",
        "model": "ro.product.model",
        "android": "ro.build.version.release",
        "sdk": "ro.build.version.sdk",
        "rom": "ro.build.display.id",
        "abi": "ro.product.cpu.abi",
        "slot": "ro.boot.slot_suffix",
        "flash_locked": "ro.boot.flash.locked",
        "verified_boot": "ro.boot.verifiedbootstate",
        "oem_unlock_supported": "ro.oem_unlock_supported",
        "oem_unlock_allowed": "sys.oem_unlock_allowed",
    }
    out: dict[str, Any] = {"serial": serial, "mode": dev["mode"]}
    for key, prop in props.items():
        code, val = adb("-s", serial, "shell", "getprop", prop, timeout=10)
        out[key] = val.strip() if code == 0 else ""
    code, val = adb("-s", serial, "shell", "uname", "-r", timeout=10)
    out["kernel"] = val.strip() if code == 0 else ""

    unknown: list[str] = []
    for part in ("init_boot", "boot", "vendor_boot"):
        present = image.has_partition(serial, part)
        out[f"has_{part}"] = bool(present)
        if present is None:
            unknown.append(part)
        kb = image.partition_size_kb(serial, part)
        if kb:
            out[f"{part}_size_mb"] = round(kb / 1024, 1)
    if unknown:
        out["partitions_unknown"] = unknown

    if out["has_init_boot"] and out["has_boot"]:
        out["partition_note"] = "同时存在 boot 与 init_boot（Android 13+ GKI 机型）→ Root 必须刷 init_boot"
        out["recommended_partition"] = "init_boot"
    elif out["has_init_boot"]:
        out["partition_note"] = "只有 init_boot 可见"
        out["recommended_partition"] = "init_boot"
    elif "init_boot" in unknown:

        out["partition_note"] = ("设备分区表不可读，init_boot 存在性未知；"
                                 "已按 Android 13+ 推定 init_boot，依据来源：sdk_heuristic")
        out["recommended_partition"] = "init_boot"
    else:
        out["partition_note"] = "无 init_boot（Android 12 及更早机型）→ 刷 boot"
        out["recommended_partition"] = "boot"

    out["bootloader_unlocked"] = out.get("flash_locked") == "0"
    warnings: list[str] = []
    if not out["bootloader_unlocked"]:
        warnings.append("Bootloader 未解锁，需先解锁（会清空数据）后才能刷 Root；"
                        "可执行 memekit bl status / bl unlock")
    allowed = bl.parse_prop_bool(out.get("oem_unlock_allowed", ""))
    if allowed is False:
        warnings.append("开发者选项里的「OEM 解锁」开关未打开，解锁命令会失败")
    elif allowed is None:

        warnings.append("sys.oem_unlock_allowed 未暴露，OEM 解锁开关状态无法自动判定")
    return ok(out, warnings)

def cmd_bl_status(ns: argparse.Namespace) -> int:
    data = bl.status(ns.serial)
    warns = data.pop("warnings", [])
    return ok(data, warns)

def cmd_bl_unlock(ns: argparse.Namespace) -> int:
    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED",
                               "解锁 Bootloader 会清空手机全部数据且不可撤销，需要 --yes 确认"))
    data = bl.unlock(ns.serial, method=ns.method, timeout=ns.timeout,
                     reboot_on_fail=ns.reboot_on_fail)
    if data.get("unlocked") or data.get("already_unlocked"):
        return ok(data)

    return emit({"ok": False, "code": data.get("code", "UNLOCK_FAILED"),
                 "message": data.get("hint", "解锁失败"), "data": data}, 1)

def cmd_bl_recover(ns: argparse.Namespace) -> int:
    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED", "将重启设备回系统，需要 --yes 确认"))
    data = bl.recover(ns.serial)
    return ok(data) if data.get("recovered") else emit(
        {"ok": False, "code": "RECOVER_FAILED", "message": data.get("note", ""), "data": data}, 1)

def cmd_driver_status(_: argparse.Namespace) -> int:
    data = driver.status()
    if data.get("diagnosis") == "DRIVER_MISSING":
        return emit({"ok": False, "code": "DRIVER_MISSING", "message": data.get("hint", ""),
                     "data": data}, 1)
    return ok(data)

def cmd_driver_install(ns: argparse.Namespace) -> int:
    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED", "将弹出 UAC 提权并启动安装向导，需要 --yes 确认"))
    data = driver.install(ns.which)
    return ok(data) if data.get("installed") else emit(
        {"ok": False, "code": data.get("code", "INSTALL_FAILED"), "message": data.get("note", ""),
         "data": data}, 1)

def _resolve_partition(serial: str, requested: str, img: dict[str, Any]) -> tuple[str, list[str]]:

    warns: list[str] = []
    has_init = image.has_partition(serial, "init_boot")

    if requested != "auto":
        part = requested
    elif img.get("kind_source") == "filename":
        part = img["kind_guess"]
        warns.append(f"按镜像文件名推断分区为 {part}")
    else:
        part = "init_boot" if has_init is not False else "boot"
        warns.append(f"镜像文件名无提示，按设备分区推测为 {part}")

    if has_init and part == "boot":
        warns.append("该机型存在 init_boot：Android 13+ 的 ramdisk 已从 boot 拆到这里，"
                     "刷 boot 无法生效 Root（需 --force 才能强行继续）")
    if has_init is False and part == "init_boot":
        warns.append("该机型没有 init_boot 分区，刷入会失败")
    return part, warns

_APK_INSTALL_HINTS: list[tuple[str, str, str, str]] = [
    ("INSTALL_FAILED_USER_RESTRICTED", "APK_INSTALL_BLOCKED",
     "设备端拒绝安装", "usb_install_disabled_or_dialog_unconfirmed"),
    ("INSTALL_CANCELED_BY_USER", "APK_INSTALL_CANCELED",
     "设备端取消了安装或确认超时", "install_cancelled"),
    ("INSTALL_FAILED_VERIFICATION_FAILURE", "APK_INSTALL_VERIFY_BLOCKED",
     "系统安装校验拦截", "install_verification_blocked"),
    ("INSTALL_FAILED_UPDATE_INCOMPATIBLE", "APK_INSTALL_SIGNATURE_CONFLICT",
     "同包名不同签名，无法覆盖", "signature_conflict"),
    ("INSTALL_FAILED_VERSION_DOWNGRADE", "APK_INSTALL_DOWNGRADE",
     "设备端已安装更高版本", "version_downgrade"),
    ("INSTALL_FAILED_INSUFFICIENT_STORAGE", "APK_INSTALL_NO_SPACE",
     "设备存储空间不足", "insufficient_storage"),
    ("INSTALL_FAILED_INVALID_APK", "APK_INVALID",
     "APK 文件无效或与设备架构不匹配", "apk_invalid"),
    ("INSTALL_PARSE_FAILED", "APK_INVALID",
     "APK 解析失败", "apk_parse_failed"),
    ("device unauthorized", "USB_UNAUTHORIZED",
     "USB 调试未授权", "usb_debugging_unauthorized"),
    ("device still authorizing", "USB_UNAUTHORIZED",
     "USB 调试授权待确认", "usb_debugging_pending"),
    ("no devices/emulators found", "DEVICE_DISCONNECTED",
     "安装过程中设备断开", "device_disconnected"),
]

def _apk_install_error(raw: str) -> AgentError:

    low = raw.lower()
    for needle, code, msg, cause in _APK_INSTALL_HINTS:
        if needle.lower() in low:
            return AgentError(code, msg, f"cause={cause}")
    return AgentError("APK_INSTALL_FAILED", raw[:400], "cause=unclassified")

def _on_step_start(step_id: str, name: str, manager: str) -> None:

    progress("step_start", name, step=step_id)
    if "APK" in name and "安装" in name:
        progress("user_action_required", "设备端安装确认待完成",
                 step=step_id, action="confirm_apk_install",
                 manager=manager, blocking=True)

def cmd_payload_list(ns: argparse.Namespace) -> int:
    man = payload.manifest(ns.rom)
    data = {k: v for k, v in man.items() if k not in ("metadata_text", "loc")}
    data["loc"] = man["loc"]
    return ok(data)

def cmd_payload_extract(ns: argparse.Namespace) -> int:
    out = Path(ns.out).expanduser().resolve() if ns.out else work_root() / "rom"
    got = payload.extract(ns.rom, out, ns.partitions,
                          on_log=lambda m: progress("payload", m))
    return ok(got)

def cmd_payload_verify(ns: argparse.Namespace) -> int:
    v = payload.verify_rom(ns.rom, ns.serial)
    okish = v.get("match") is not False
    return emit({"ok": okish, "code": "OK" if okish else "ROM_VERSION_MISMATCH",
                 "message": "" if okish else "；".join(v.get("warnings", [])),
                 "data": v, "warnings": v.get("warnings", [])}, 0 if okish else 1)

def cmd_root_install(ns: argparse.Namespace) -> int:

    if bool(ns.boot) == bool(ns.rom):
        return fail(AgentError("BAD_ARGS", "必须且只能指定 --rom 或 --boot 之一",
                               "推荐 --rom 指向 OTA 全量包，由 CLI 自动解包并校验版本"))

    mgr = MANAGERS.get(ns.manager)
    if not mgr:
        return fail(AgentError("BAD_MANAGER", f"未知管理器 {ns.manager}", f"可选：{', '.join(MANAGERS)}"))
    br = bin_root()
    apk = (br / "root_managers" / mgr["apk"]) if br else None
    if not apk or not apk.exists():
        return fail(AgentError("MANAGER_APK_MISSING", f"缺少 {mgr['apk']}",
                               "把对应管理器 APK 放到 bin/root_managers/ 下"))

    dev = pick_serial(ns.serial)
    require_mode(dev, "system")
    serial = dev["serial"]

    work = Path(ns.work_dir).expanduser().resolve() if ns.work_dir else work_root() / "root"
    work.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []

    code, locked = adb("-s", serial, "shell", "getprop", "ro.boot.flash.locked", timeout=10)
    if locked.strip() != "0":
        return fail(AgentError("BOOTLOADER_LOCKED", "Bootloader 未解锁，刷入必然失败",
                               "先执行 memekit bl status 查看解锁条件，再用 memekit bl unlock 解锁"))
    code, vb = adb("-s", serial, "shell", "getprop", "ro.boot.verifiedbootstate", timeout=10)
    if vb.strip() == "green" and not ns.allow_verified_boot:
        return fail(AgentError("VERIFIED_BOOT_ON", "设备处于 green 校验启动状态",
                               "确认已关闭 AVB/dm-verity 后再加 --allow-verified-boot"))

    boot: Path | None = None
    img: dict[str, Any] = {}
    partition = ""

    if ns.rom:

        v = payload.verify_rom(ns.rom, serial)
        warnings += v.get("warnings", [])
        if v.get("match") is False and not ns.force:
            return fail(AgentError("ROM_VERSION_MISMATCH", "；".join(v["warnings"]),
                                   "换用与设备当前系统版本一致的官方全量包；确认要强行继续才加 --force"))

        man = payload.manifest(ns.rom)
        if not (man["has_boot"] or man["has_init_boot"]):
            return fail(AgentError("PARTITION_NOT_IN_ROM",
                                   "这个包里既没有 boot 也没有 init_boot",
                                   "确认是全量包而不是增量包；小米线刷包请解压后用 --boot 指向 images/ 里的镜像"))
        device_has_init = image.has_partition(serial, "init_boot")
        if device_has_init is None:
            warnings.append("无法读取设备分区表，按包内分区推断目标分区")

        if man["has_init_boot"] and device_has_init is not False:
            partition = "init_boot"
        elif man["has_boot"]:
            partition = "boot"
            if device_has_init and not ns.force:
                return fail(AgentError("PARTITION_NOT_IN_ROM",
                                       "设备有 init_boot 分区，但包里只有 boot——这个包大概率不是给这台机器的",
                                       "换成包含 init_boot 的对应机型全量包；确认要强行继续才加 --force"))
        else:
            partition = "init_boot"
    else:
        boot = Path(ns.boot).expanduser().resolve()
        if not boot.is_file():
            return fail(AgentError("BOOT_IMG_MISSING", f"镜像不存在：{boot}",
                                   "boot.img / init_boot.img 需从与手机当前系统版本一致的官方固件包中提取；"
                                   "也可以直接用 --rom 指定全量包"))
        img = image.inspect(boot)
        partition, pwarn = _resolve_partition(serial, ns.partition, img)
        if "无法生效" in " ".join(pwarn) and not ns.force:
            return fail(AgentError("WRONG_PARTITION",
                                   "该机型必须刷 init_boot 分区，而你给的是 boot 镜像",
                                   "改用 --rom 指向全量包让 CLI 自动提取；确认要强行继续才加 --force"))
        if "没有 init_boot" in " ".join(pwarn) and not ns.force:
            return fail(AgentError("WRONG_PARTITION", "该机型没有 init_boot 分区", "改用 --partition boot"))
        if not img["valid"]:
            return fail(AgentError("BOOT_IMG_INVALID", f"{boot.name} 不是合法的引导镜像",
                                   img.get("reason", "")))
        warnings += pwarn

        warn_x = image.cross_check(img, serial, partition)
        fatal = [w for w in warn_x if "大于" in w or "非法" in w]
        if fatal:
            return fail(AgentError("IMAGE_MISMATCH", "；".join(fatal),
                                   "镜像与目标分区不匹配，刷入会失败甚至变砖"))
        warnings += warn_x

    if ns.dry_run:

        return ok({"dry_run": True, "serial": serial,
                   "source": ns.rom or str(boot),
                   "boot_img": str(boot) if boot else None,
                   "image_kind": img.get("kind_guess") or partition,
                   "image_size_mb": img.get("size_mb"),
                   "partition": partition,
                   "manager": ns.manager, "flash_mode": ns.flash_mode,
                   "will_install_apk": str(apk),
                   "will_extract": None if boot else partition,
                   "executed": False, "requires_confirm_flag": "--yes"}, warnings)

    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED",
                               "该操作会安装 APK、修补并刷写引导分区，需要 --yes 确认"))

    if boot is None:

        progress("payload_extract", f"从全量包中解出 {partition}（只解这一个分区）",
                 source=ns.rom)
        got = payload.extract(ns.rom, work / "rom", partition,
                              on_log=lambda m: progress("payload", m))
        boot = Path(got["extracted"][0]["path"])
        warnings.append(f"已从全量包解出 {partition}：{boot.name} "
                        f"({got['extracted'][0]['size_mb']}MB)")

        img = image.inspect(boot)
        if not img["valid"]:
            return fail(AgentError("BOOT_IMG_INVALID", f"{boot.name} 不是合法的引导镜像",
                                   img.get("reason", "")))
        warn_x = image.cross_check(img, serial, partition)
        fatal = [w for w in warn_x if "大于" in w or "非法" in w]
        if fatal:
            return fail(AgentError("IMAGE_MISMATCH", "；".join(fatal),
                                   "镜像与目标分区不匹配，刷入会失败甚至变砖"))
        warnings += warn_x

    try:
        from app.logic.boot_patch import BootPatchLogic
    except Exception as e:
        return fail(AgentError("PATCH_LOGIC_MISSING", f"无法加载修补逻辑：{e}",
                               "把 memekit_agent/ 放到项目根目录，与 app/ 同级"))

    logic = BootPatchLogic(
        adb_path=which("adb") or "adb",
        fastboot_path=which("fastboot") or "fastboot",
        log_callback=lambda m: progress("patch", str(m)),
        step_start_callback=lambda sid, name: _on_step_start(sid, name, mgr["label"]),
        step_finish_callback=lambda sid, ok_, detail: progress(
            "step_finish", detail or ("成功" if ok_ else "失败"), step=sid, success=ok_),
        stop_flag_check=lambda: False,
    )
    try:
        patched = logic.patch_and_flash(
            boot_img=str(boot), apk_path=str(apk), manager_name=mgr["label"],
            flash_partition=partition, flash_mode=ns.flash_mode, serial=serial,
            work_dir=work / "patch", package_name=mgr["pkg"],
        )
    except Exception as e:

        if "APK_INSTALL_FAILED" in str(e):
            return fail(_apk_install_error(str(e)))
        return fail(AgentError("PATCH_OR_FLASH_FAILED", str(e),
                               "最常见原因是镜像与固件版本不匹配。若设备卡在 fastboot，"
                               "执行 memekit bl recover --yes 先回系统"))

    patched_path = Path(patched)
    return ok({"serial": serial, "manager": ns.manager, "partition": partition,
               "flashed": True, "rooted": True,
               "patched_image": str(patched_path) if patched_path.exists() else None,
               "work_dir_cleaned": True}, warnings)

def _load_patch_module():

    try:
        from app.logic import boot_patch
        return boot_patch
    except Exception as e:
        raise AgentError("PATCH_LOGIC_MISSING", f"无法加载修补逻辑：{e}",
                         "把 memekit_agent/ 放到项目根目录（与 app/ 同级），"
                         "或设置环境变量 MEMEKIT_PROJECT 指向原项目根目录") from e

def _new_logic(bp, mgr: dict[str, str]):
    return bp.BootPatchLogic(
        adb_path=which("adb") or "adb",
        fastboot_path=which("fastboot") or "fastboot",
        log_callback=lambda m: progress("patch", str(m)),
        step_start_callback=lambda sid, name: _on_step_start(sid, name, mgr["label"]),
        step_finish_callback=lambda sid, ok_, detail: progress(
            "step_finish", detail or ("成功" if ok_ else "失败"), step=sid, success=ok_),
        stop_flag_check=lambda: False,
    )

def cmd_root_patch(ns: argparse.Namespace) -> int:

    mgr = MANAGERS.get(ns.manager)
    if not mgr:
        return fail(AgentError("BAD_MANAGER", f"未知管理器 {ns.manager}", f"可选：{', '.join(MANAGERS)}"))
    br = bin_root()
    apk = (br / "root_managers" / mgr["apk"]) if br else None
    if not apk or not apk.exists():
        return fail(AgentError("MANAGER_APK_MISSING", f"缺少 {mgr['apk']}",
                               "把对应管理器 APK 放到 bin/root_managers/ 下"))

    dev = pick_serial(ns.serial)
    require_mode(dev, "system")
    serial = dev["serial"]

    boot = Path(ns.boot).expanduser().resolve()
    if not boot.is_file():
        return fail(AgentError("BOOT_IMG_MISSING", f"镜像不存在：{boot}",
                               "先把官方全量包里的 init_boot.img 解出来（payload extract）"))
    img = image.inspect(boot)
    if not img["valid"]:
        return fail(AgentError("BOOT_IMG_INVALID", f"{boot.name} 不是合法的引导镜像",
                               img.get("reason", "")))

    partition, pwarn = _resolve_partition(serial, ns.partition, img)
    if "无法生效" in " ".join(pwarn) and not ns.force:
        return fail(AgentError("WRONG_PARTITION", "该机型必须刷 init_boot 分区，而你给的是 boot 镜像",
                               "改用 init_boot.img；确认要强行继续才加 --force"))
    if "没有 init_boot" in " ".join(pwarn) and not ns.force:
        return fail(AgentError("WRONG_PARTITION", "该机型没有 init_boot 分区", "改用 --partition boot"))
    fatal = [w for w in image.cross_check(img, serial, partition) if "大于" in w or "非法" in w]
    if fatal:
        return fail(AgentError("IMAGE_MISMATCH", "；".join(fatal), "镜像与目标分区不匹配"))

    work = Path(ns.work_dir).expanduser().resolve() if ns.work_dir else work_root() / "patch"
    work.mkdir(parents=True, exist_ok=True)

    if ns.dry_run:
        return ok({"dry_run": True, "serial": serial, "boot_img": str(boot),
                   "partition": partition, "manager": ns.manager,
                   "will_install_apk": str(apk), "out_dir": str(work),
                   "will_flash": False, "executed": False,
                   "requires_confirm_flag": "--yes"}, pwarn)

    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED",
                               "修补会向手机安装管理器 APK 并在手机端跑修补脚本，需要 --yes 确认"))

    bp = _load_patch_module()
    manager_type = bp.MANAGER_NAME_TO_TYPE.get(mgr["label"], bp.MANAGER_TYPE_MAGISK)
    logic = _new_logic(bp, mgr)

    try:
        if ns.skip_apk_install:

            progress("step_skip", "已跳过管理器 APK 安装（--skip-apk-install）", step="install")
        else:

            _on_step_start("install", f"安装 {mgr['label']} APK", mgr["label"])
            logic.install_manager_apk(serial, str(apk), mgr["label"])
            if mgr["pkg"]:
                logic.verify_manager_installed(serial, mgr["pkg"], mgr["label"])
            progress("step_finish", "成功", step="install", success=True)

        abi = logic.read_device_abi(serial)
        progress("step_start", f"提取修补工具（{abi}）", step="extract")
        extract_dir, rel = logic.extract_kit_from_apk(
            str(apk), work / "boot_patch_temp", abi, manager_type)
        progress("step_finish", f"{len(rel)} 个文件", step="extract", success=True)

        remote = bp.REMOTE_WORK_DIR
        logic.recreate_remote_dir(serial, remote)
        logic.push_files_to_remote(serial, extract_dir, rel, remote)
        logic.push_boot_to_remote(serial, str(boot), remote)
        logic.set_remote_permissions(serial, remote)
        logic.verify_remote_tmp(serial, remote, manager_type)
        logic.verify_remote_boot_input(serial, remote, manager_type)

        progress("step_start", "执行修补", step="patch")
        remote_out = logic.execute_patch(serial, remote, manager_type, partition=partition)
        progress("step_finish", "成功", step="patch", success=True)

        patched = work / f"patched_{partition}_{int(time.time())}.img"
        logic.pull_patched_image(serial, remote_out, patched)
    except AgentError:
        raise
    except Exception as e:
        if "APK_INSTALL_FAILED" in str(e):
            return fail(_apk_install_error(str(e)))
        return fail(AgentError("PATCH_FAILED", str(e),
                               "修补失败不会影响手机（没碰任何分区）。可直接重试；"
                               "仍失败就换一个管理器，或确认 APK 完整"))
    finally:
        try:
            logic.cleanup_remote_dir(serial, bp.REMOTE_WORK_DIR)
        except Exception:
            pass

    if not patched.exists():
        return fail(AgentError("PATCH_OUTPUT_MISSING", "修补流程结束但没有拿到修补后的镜像"))
    return ok({"serial": serial, "manager": ns.manager, "manager_label": mgr["label"],
               "partition": partition, "source_img": str(boot),
               "patched_image": str(patched),
               "patched_size_mb": round(patched.stat().st_size / 1048576, 2),
               "flashed": False,
               "flash_input": {"image": str(patched), "partition": partition,
                               "serial": serial}}, pwarn)

def cmd_root_flash(ns: argparse.Namespace) -> int:

    img_path = Path(ns.image).expanduser().resolve()
    if not img_path.is_file():
        return fail(AgentError("BOOT_IMG_MISSING", f"镜像不存在：{img_path}"))

    info = image.inspect(img_path)
    if not info["valid"]:
        return fail(AgentError("BOOT_IMG_INVALID", f"{img_path.name} 不是合法的引导镜像",
                               info.get("reason", "")))

    dev = pick_serial(ns.serial)
    serial = dev["serial"]
    require_mode(dev, "system")
    partition = ns.partition
    if partition == "auto":
        partition = info.get("kind_guess") or "boot"

    warnings: list[str] = []
    code, locked = adb("-s", serial, "shell", "getprop", "ro.boot.flash.locked", timeout=10)
    if locked.strip() != "0":
        return fail(AgentError("BOOTLOADER_LOCKED", "Bootloader 未解锁，刷入必然失败",
                               "先解锁 Bootloader（会清空数据）"))

    fatal = [w for w in image.cross_check(info, serial, partition) if "大于" in w or "非法" in w]
    if fatal:
        return fail(AgentError("IMAGE_MISMATCH", "；".join(fatal), "镜像与目标分区不匹配"))
    warnings += image.cross_check(info, serial, partition)

    if ns.dry_run:
        return ok({"dry_run": True, "serial": serial, "image": str(img_path),
                   "partition": partition, "reboot_to": ns.flash_mode.lower(),
                   "executed": False, "requires_confirm_flag": "--yes"}, warnings)
    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED", "刷入引导分区不可逆，需要 --yes 确认"))

    target = "fastboot" if ns.flash_mode == "Fastbootd" else "bootloader"
    progress("flash", f"重启到 {target} 并刷入 {partition}", image=str(img_path))
    code, out = adb("-s", serial, "reboot", target, timeout=15)
    if code != 0:
        return fail(AgentError("REBOOT_FAILED", out.strip()[:300]))
    time.sleep(8)

    fb = which("fastboot") or "fastboot"
    code, out = run([fb, "-s", serial, "flash", partition, str(img_path)], timeout=600)
    if code != 0:
        return fail(AgentError("FLASH_FAILED", out.strip()[:500],
                               "设备可能停在 fastboot；用 memekit bl recover --yes 回系统"))
    code, out2 = run([fb, "-s", serial, "reboot"], timeout=30)
    return ok({"serial": serial, "partition": partition, "flashed": True,
               "rooted": True, "image": str(img_path),
               "reboot_sent": code == 0}, warnings)

def cmd_reboot(ns: argparse.Namespace) -> int:
    dev = pick_serial(ns.serial)
    serial = dev["serial"]
    if not ns.yes:
        return fail(AgentError("CONFIRM_REQUIRED", f"将重启设备到 {ns.to}，需要 --yes 确认"))
    if dev["mode"] == "system":

        args = ["-s", serial, "reboot"] + ([] if ns.to == "system" else [ns.to])
        code, out = adb(*args, timeout=15)
    elif dev["mode"] in ("bootloader", "fastbootd"):
        code, out = run([which("fastboot") or "fastboot", "-s", serial, "reboot"], timeout=20)
    else:
        return fail(AgentError("WRONG_MODE", f"当前模式 {dev['mode']} 不支持该重启方式"))
    if code != 0:
        return fail(AgentError("REBOOT_FAILED", out.strip()[:300]))
    return ok({"serial": serial, "reboot_to": ns.to})

def build_parser() -> argparse.ArgumentParser:
    from . import __version__

    p = argparse.ArgumentParser(prog="memekit-agent", description="MemeKit For Agent 版（Root / 解锁 / 驱动）")
    p.add_argument("-V", "--version", action="version",
                   version=f"%(prog)s {__version__}（配套 MemeKit V{__version__}）")

    sub = p.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="环境自检").set_defaults(func=cmd_doctor)
    sub.add_parser("devices", help="列出所有设备").set_defaults(func=cmd_devices)

    pi = sub.add_parser("info", help="设备信息（含 boot / init_boot 双分区探测）")
    pi.add_argument("--serial", default="")
    pi.set_defaults(func=cmd_info)

    blp = sub.add_parser("bl", help="Bootloader 锁状态与解锁")
    bls = blp.add_subparsers(dest="bl_cmd", required=True)

    b1 = bls.add_parser("status", help="查看锁状态")
    b1.add_argument("--serial", default="")
    b1.set_defaults(func=cmd_bl_status)

    b2 = bls.add_parser("unlock", help="解锁（会清空数据）")
    b2.add_argument("--serial", default="")
    b2.add_argument("--method", default="auto", choices=list(bl.UNLOCK_METHODS))
    b2.add_argument("--timeout", type=int, default=90, help="等待用户在手机上确认的秒数")
    b2.add_argument("--reboot-on-fail", action="store_true", help="失败后自动重启回系统")
    b2.add_argument("--yes", action="store_true")
    b2.set_defaults(func=cmd_bl_unlock)

    b3 = bls.add_parser("recover", help="从 fastboot 重启回系统")
    b3.add_argument("--serial", default="")
    b3.add_argument("--yes", action="store_true")
    b3.set_defaults(func=cmd_bl_recover)

    dv = sub.add_parser("driver", help="USB 驱动（仅 Windows）")
    dvs = dv.add_subparsers(dest="driver_cmd", required=True)
    d1 = dvs.add_parser("status", help="检测驱动是否缺失")
    d1.set_defaults(func=cmd_driver_status)
    d2 = dvs.add_parser("install", help="提权安装驱动")
    d2.add_argument("--which", default="auto", choices=["auto", *driver.DRIVERS])
    d2.add_argument("--yes", action="store_true")
    d2.set_defaults(func=cmd_driver_install)

    pg = sub.add_parser("payload", help="OTA 全量包 / payload.bin 处理")
    pgs = pg.add_subparsers(dest="payload_cmd", required=True)
    g1 = pgs.add_parser("list", help="只看包内分区清单（不解包）")
    g1.add_argument("--rom", required=True)
    g1.set_defaults(func=cmd_payload_list)
    g2 = pgs.add_parser("extract", help="解出指定分区")
    g2.add_argument("--rom", required=True)
    g2.add_argument("--partitions", default="boot,init_boot")
    g2.add_argument("--out", default="", help="默认写到 work 目录")
    g2.set_defaults(func=cmd_payload_extract)
    g3 = pgs.add_parser("verify", help="校验包与本机版本/机型是否匹配")
    g3.add_argument("--rom", required=True)
    g3.add_argument("--serial", default="")
    g3.set_defaults(func=cmd_payload_verify)

    root = sub.add_parser("root", help="Root 相关")
    root_sub = root.add_subparsers(dest="root_cmd", required=True)

    pin = root_sub.add_parser("install", help="修补并刷入")
    pin.add_argument("--rom", default="", help="OTA 全量包或 payload.bin（推荐，自动解包+校验版本）")
    pin.add_argument("--boot", default="", help="已解出的 boot.img / init_boot.img 路径")
    pin.add_argument("--manager", default="magisk", choices=list(MANAGERS))
    pin.add_argument("--partition", default="auto", choices=["auto", "boot", "init_boot"])
    pin.add_argument("--flash-mode", default="Bootloader", choices=["Bootloader", "Fastbootd"])
    pin.add_argument("--serial", default="")
    pin.add_argument("--work-dir", default="", help="默认写到 work 目录（打包版在程序旁边）")
    pin.add_argument("--dry-run", action="store_true")
    pin.add_argument("--allow-verified-boot", action="store_true")
    pin.add_argument("--force", action="store_true", help="忽略分区不匹配警告")
    pin.add_argument("--yes", action="store_true")
    pin.set_defaults(func=cmd_root_install)

    pp = root_sub.add_parser("patch", help="只修补镜像（不刷入、不重启）")
    pp.add_argument("--boot", required=True, help="boot.img / init_boot.img 路径")
    pp.add_argument("--manager", default="magisk", choices=list(MANAGERS))
    pp.add_argument("--partition", default="auto", choices=["auto", "boot", "init_boot"])
    pp.add_argument("--serial", default="")
    pp.add_argument("--work-dir", default="", help="修补产物保存目录（默认 work/patch）")
    pp.add_argument("--dry-run", action="store_true")
    pp.add_argument("--force", action="store_true")
    pp.add_argument("--skip-apk-install", action="store_true",
                    help="不安装管理器 APK，只修补（手机上不会多装一个 App）")
    pp.add_argument("--yes", action="store_true")
    pp.set_defaults(func=cmd_root_patch)

    pf = root_sub.add_parser("flash", help="刷入已修补的镜像（不可逆）")
    pf.add_argument("--image", required=True, help="修补后的镜像路径")
    pf.add_argument("--partition", default="auto", choices=["auto", "boot", "init_boot"])
    pf.add_argument("--flash-mode", default="Bootloader", choices=["Bootloader", "Fastbootd"])
    pf.add_argument("--serial", default="")
    pf.add_argument("--dry-run", action="store_true")
    pf.add_argument("--yes", action="store_true")
    pf.set_defaults(func=cmd_root_flash)

    prb = sub.add_parser("reboot", help="重启设备到指定模式")
    prb.add_argument("--to", default="system",
                     choices=["system", "bootloader", "fastbootd", "recovery", "edl"])
    prb.add_argument("--serial", default="")
    prb.add_argument("--yes", action="store_true")
    prb.set_defaults(func=cmd_reboot)

    pgui = sub.add_parser("gui", aliases=["window"], help="打开命令行控制台窗口（人用）")
    pgui.add_argument("rest", nargs="*", help="启动后立即执行的命令，如 doctor")
    pgui.set_defaults(func=cmd_gui)
    return p

def cmd_gui(ns: argparse.Namespace) -> int:
    from .gui import main as gui_main

    return gui_main(getattr(ns, "rest", []) or None)

def _same_path(a: str, b: str) -> bool:

    try:
        x = os.path.normcase(os.path.abspath(a)).rstrip(os.sep)
        y = os.path.normcase(os.path.abspath(b)).rstrip(os.sep)
        return x == y
    except (OSError, ValueError):
        return False

_HUMAN_HELP = """MemeKit For Agent V5.2.0
命令行控制台窗口未能启动（Tkinter 不可用）。
可用命令： memekit-agent --help
"""

def _no_command() -> int:

    if human.is_human():
        try:
            from .gui import main as gui_main

            return gui_main()
        except Exception:
            print(_HUMAN_HELP)
            human.pause()
            return 0

    return emit({"ok": False, "code": "NO_COMMAND",
                 "message": "缺少子命令，没有执行任何操作",
                 "data": {"commands": ["doctor", "devices", "info", "bl", "driver",
                                       "payload", "root", "reboot", "gui"]}}, 2)

def main(argv: list[str] | None = None) -> int:
    image.reset_cache()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return _no_command()
    ns = build_parser().parse_args(args)
    try:
        return int(ns.func(ns))
    except AgentError as e:
        return fail(e)
    except KeyboardInterrupt:
        return fail(AgentError("INTERRUPTED", "被中断"))
    except Exception as e:

        import traceback

        traceback.print_exc(file=sys.stderr)
        return fail(AgentError("INTERNAL_ERROR", f"{type(e).__name__}: {e}",
                               "cause=unhandled_exception"))
