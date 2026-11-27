

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any

BOOT_MAGIC = b"ANDROID!"

INIT_BOOT_MAX = 32 * 1024 * 1024

def inspect(path: str | Path) -> dict[str, Any]:

    p = Path(path)
    if not p.is_file():
        return {"valid": False, "reason": "NOT_A_FILE", "path": str(p)}

    size = p.stat().st_size
    if size == 0:
        return {"valid": False, "reason": "EMPTY_FILE", "path": str(p)}

    with p.open("rb") as f:
        head = f.read(0x30)
    magic_ok = head[:8] == BOOT_MAGIC

    header_version = None
    if magic_ok and len(head) >= 0x2C:

        val = struct.unpack_from("<I", head, 0x28)[0]
        if val in (3, 4):
            header_version = val

    name = p.name.lower()
    if "init_boot" in name:
        kind = "init_boot"
        kind_source = "filename"
    elif "boot" in name and "vendor" not in name:
        kind = "boot"
        kind_source = "filename"
    elif size <= INIT_BOOT_MAX:
        kind = "init_boot"
        kind_source = "size"
    else:
        kind = "boot"
        kind_source = "size"

    return {
        "valid": magic_ok,
        "path": str(p),
        "size": size,
        "size_mb": round(size / 1024 / 1024, 1),
        "magic_ok": magic_ok,
        "header_version": header_version,
        "kind_guess": kind,
        "kind_source": kind_source,
        "reason": "" if magic_ok else "BAD_MAGIC（文件头不是 ANDROID!，可能不是引导镜像，或被压缩/加密过）",
    }

_BY_NAME_DIRS = ("/dev/block/by-name", "/dev/block/bootdevice/by-name")
_PROBE_CACHE: dict[str, Any] = {}

def reset_cache() -> None:

    _PROBE_CACHE.clear()

def _shell(serial: str, *args: str, timeout: int = 10) -> tuple[int, str]:
    from .device import adb

    return adb("-s", serial, "shell", *args, timeout=timeout)

def _prop(serial: str, key: str) -> str:
    code, out = _shell(serial, "getprop", key)
    return out.strip() if code == 0 else ""

def _slot(serial: str) -> str:

    key = f"slot:{serial}"
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    s = _prop(serial, "ro.boot.slot_suffix").strip()
    if s not in ("_a", "_b"):
        s = "_" + s if s in ("a", "b") else ""
    _PROBE_CACHE[key] = s
    return s

def _by_name(serial: str) -> set[str]:

    key = f"names:{serial}"
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    names: set[str] = set()
    for d in _BY_NAME_DIRS:
        code, out = _shell(serial, "ls", d)
        if code != 0 or "No such file" in out:
            continue
        got = {ln.strip().rstrip("/") for ln in out.splitlines() if ln.strip()}
        got = {g for g in got if " " not in g and not g.startswith("ls:")}
        if got:
            names = got
            break
    _PROBE_CACHE[key] = names
    return names

def _proc_table(serial: str) -> dict[str, int]:

    key = f"proc:{serial}"
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    table: dict[str, int] = {}
    code, out = _shell(serial, "cat", "/proc/partitions")
    if code == 0:
        for line in out.splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[2].isdigit():
                table[parts[3]] = int(parts[2])
    _PROBE_CACHE[key] = table
    return table

def _candidates(serial: str, partition: str) -> list[str]:

    slot = _slot(serial)
    names = [f"{partition}{slot}", partition] if slot else [partition]
    return list(dict.fromkeys(names))

def _block_target(serial: str, partition: str) -> str | None:

    for name in _candidates(serial, partition):
        for d in _BY_NAME_DIRS:
            code, out = _shell(serial, "ls", "-l", f"{d}/{name}")
            if code != 0:
                continue
            for line in out.splitlines():
                if "->" in line:
                    return line.rsplit("->", 1)[1].strip().rstrip("/").rsplit("/", 1)[-1]
    return None

def partition_size_kb(serial: str, partition: str) -> int | None:

    key = f"size:{serial}:{partition}"
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]

    size: int | None = None
    table = _proc_table(serial)
    blk = _block_target(serial, partition)
    if blk and blk in table:
        size = table[blk]
    else:
        for name in _candidates(serial, partition):
            if name in table:
                size = table[name]
                break
    if size is None:
        for name in _candidates(serial, partition):
            for d in _BY_NAME_DIRS:
                code, out = _shell(serial, "blockdev", "--getsize64", f"{d}/{name}")
                if code == 0 and out.strip().isdigit():
                    size = int(out.strip()) // 1024
                    break
            if size is not None:
                break
    _PROBE_CACHE[key] = size
    return size

def has_partition(serial: str, partition: str) -> bool | None:

    names = _by_name(serial)
    if names:
        for name in _candidates(serial, partition):
            if name in names:
                return True

        if any(f"{partition}{s}" in names for s in ("_a", "_b")):
            return True
        return False
    if partition_size_kb(serial, partition) is not None:
        return True

    sdk = _prop(serial, "ro.build.version.sdk")
    if sdk.isdigit():
        if partition == "init_boot":
            return int(sdk) >= 33
        if partition == "boot":
            return True
    return None

def cross_check(info: dict[str, Any], serial: str, partition: str) -> list[str]:

    warns: list[str] = []
    if not info.get("valid"):
        return [f"镜像非法：{info.get('reason')}"]

    guess = info.get("kind_guess")
    if guess and guess != partition:
        warns.append(
            f"镜像看起来是 {guess}（依据 {info['kind_source']}，"
            f"{info['size_mb']}MB），但你要刷的是 {partition} 分区"
        )

    kb = partition_size_kb(serial, partition)
    if kb:
        img_kb = info["size"] // 1024
        if img_kb > kb:
            warns.append(f"镜像 {img_kb}KB 大于 {partition} 分区 {kb}KB，刷入会失败")
        elif kb - img_kb > 8192:
            warns.append(f"镜像比分区小 {round((kb - img_kb) / 1024, 1)}MB，"
                         f"可能不是该分区的完整镜像（官方包里的镜像通常与分区等大）")
    return warns
