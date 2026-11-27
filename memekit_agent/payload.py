

from __future__ import annotations

import importlib.util
import struct
import zipfile
from pathlib import Path
from typing import Any, Callable

from .device import AgentError, adb, project_root

MAGIC = b"CrAU"
HEAD_LEN = 24

def _u32(b: bytes) -> int:
    return struct.unpack(">I", b)[0]

def _u64(b: bytes) -> int:
    return struct.unpack(">Q", b)[0]

def _load_pb2():

    try:
        from app.logic.payload_dumper import update_metadata_pb2 as um
        return um
    except Exception:
        pass
    for base in (project_root(), project_root().parent):
        p = base / "app" / "logic" / "payload_dumper" / "update_metadata_pb2.py"
        if p.is_file():
            spec = importlib.util.spec_from_file_location("_memekit_payload_pb2", p)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    raise AgentError("PAYLOAD_PB2_MISSING", "找不到 payload 的 protobuf 定义",
                     "确认 app/logic/payload_dumper/update_metadata_pb2.py 存在")

def _local_data_offset(path: Path, info: zipfile.ZipInfo) -> int | None:

    try:
        with path.open("rb") as f:
            f.seek(info.header_offset)
            hdr = f.read(30)
            if len(hdr) < 30 or hdr[:4] != b"PK\x03\x04":
                return None
            name_len = struct.unpack_from("<H", hdr, 26)[0]
            extra_len = struct.unpack_from("<H", hdr, 28)[0]
            return info.header_offset + 30 + name_len + extra_len
    except (OSError, struct.error):
        return None

def locate(path: str | Path) -> dict[str, Any]:

    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise AgentError("ROM_NOT_FOUND", f"文件不存在：{p}",
                         "全量包通常是 .zip（OTA）或 .bin（payload），小米线刷包是 .tgz 里的 images/ 目录")

    if zipfile.is_zipfile(p):
        with zipfile.ZipFile(p) as z:
            names = z.namelist()
            entry = next((n for n in names if n.lower().endswith("payload.bin")), "")
            if not entry:
                raise AgentError(
                    "NOT_OTA_PACKAGE",
                    "这个压缩包里没有 payload.bin",
                    "两种可能：① 小米/红米线刷包（.tgz）不是 OTA 结构，解开后直接用 images/ 里的 "
                    "boot.img 或 init_boot.img；② 这是增量包，需要全量包",
                )
            info = z.getinfo(entry)
            stored = info.compress_type == zipfile.ZIP_STORED
            offset = _local_data_offset(p, info) if stored else None
            meta = ""
            for cand in ("META-INF/com/android/metadata", "metadata"):
                if cand in names:
                    try:
                        meta = z.read(cand).decode("utf-8", "replace")
                    except Exception:
                        meta = ""
                    break
            return {"container": "zip", "path": str(p), "entry": entry, "stored": stored,
                    "payload_offset": offset, "payload_size": info.file_size,
                    "metadata_text": meta}

    with p.open("rb") as f:
        if f.read(4) != MAGIC:
            raise AgentError("NOT_PAYLOAD", f"{p.name} 不是 payload.bin（文件头不是 CrAU）",
                             "确认你选的是 OTA 包里的 payload.bin，而不是别的 .bin")
    return {"container": "bin", "path": str(p), "entry": "", "stored": True,
            "payload_offset": 0, "payload_size": p.stat().st_size, "metadata_text": ""}

def _read(loc: dict[str, Any], offset: int, size: int) -> bytes:

    if loc["container"] == "bin":
        with open(loc["path"], "rb") as f:
            f.seek(offset)
            return f.read(size)
    if loc["stored"] and loc["payload_offset"] is not None:
        with open(loc["path"], "rb") as f:
            f.seek(loc["payload_offset"] + offset)
            return f.read(size)

    with zipfile.ZipFile(loc["path"]) as z, z.open(loc["entry"]) as fp:
        if offset:
            fp.read(offset)
        return fp.read(size)

def manifest(path: str | Path) -> dict[str, Any]:

    loc = locate(path)
    head = _read(loc, 0, HEAD_LEN)
    if len(head) < HEAD_LEN or head[:4] != MAGIC:
        raise AgentError("PAYLOAD_CORRUPT", "payload 头部损坏或不完整")

    version = _u64(head[4:12])
    if version != 2:
        raise AgentError("PAYLOAD_VERSION", f"不支持的 payload 版本 {version}", "仅支持 version 2（Android 主流格式）")
    manifest_size = _u64(head[12:20])
    sig_size = _u32(head[20:24])
    if manifest_size <= 0 or manifest_size > 64 * 1024 * 1024:
        raise AgentError("PAYLOAD_CORRUPT", f"清单长度异常：{manifest_size}")

    um = _load_pb2()
    dam = um.DeltaArchiveManifest()
    dam.ParseFromString(_read(loc, HEAD_LEN, manifest_size))

    block = int(getattr(dam, "block_size", 4096) or 4096)
    parts: list[dict[str, Any]] = []
    for p in dam.partitions:
        end_block = 0
        for op in p.operations:
            for ext in op.dst_extents:
                end_block = max(end_block, int(ext.start_block) + int(ext.num_blocks))
        size = end_block * block
        op_names = {um.InstallOperation.Type.Name(op.type) for op in p.operations}
        parts.append({"name": p.partition_name, "size_mb": round(size / 1048576, 2),
                      "size": size, "ops": len(p.operations), "compression": sorted(op_names)})

    names = {p["name"] for p in parts}
    return {
        "source": loc["path"],
        "container": loc["container"],
        "total_size_mb": round(loc["payload_size"] / 1048576, 1),
        "partitions": sorted(parts, key=lambda x: -x["size"]),
        "has_boot": "boot" in names,
        "has_init_boot": "init_boot" in names,
        "has_vendor_boot": "vendor_boot" in names,
        "loc": {k: loc[k] for k in ("container", "stored", "payload_offset", "payload_size", "entry")},
        "manifest_signature_size": sig_size,
        "metadata_text": loc.get("metadata_text", ""),
    }

def extract(path: str | Path, out_dir: str | Path, partitions: str = "boot,init_boot",
            on_log: Callable[[str], None] | None = None,
            on_bytes: Callable[[int, int], None] | None = None) -> dict[str, Any]:

    loc = locate(path)
    if loc["container"] == "zip" and not loc["stored"]:
        raise AgentError(
            "PAYLOAD_DEFLATED",
            "这个 OTA 包里的 payload.bin 是压缩存储的，无法直接定位读取",
            "先用解压工具只解出 payload.bin，再用 --rom 指向它（8GB 的包解一个文件很快）",
        )

    man = manifest(path)
    names = {p["name"] for p in man["partitions"]}
    want = [x.strip() for x in partitions.split(",") if x.strip()]
    missing = [x for x in want if x not in names]
    if missing:
        raise AgentError("PARTITION_NOT_IN_ROM", f"包内没有这些分区：{', '.join(missing)}",
                         f"包内可选：{', '.join(sorted(names))[:300]}")

    out = Path(out_dir).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    try:
        from app.logic.payload_extractor import PayloadExtractor
    except ImportError as e:
        raise AgentError("PAYLOAD_DEPS_MISSING", f"解包依赖缺失：{e}",
                         "pip install zstd protobuf（见项目 requirements.txt）") from e

    ext = PayloadExtractor(
        log_callback=on_log or (lambda m: None),
        progress_callback=lambda c, t: (on_log or (lambda m: None))(f"解包进度 {c}/{t}"),
        byte_progress_callback=on_bytes,
    )
    ok_ = ext.extract(str(path), str(out), partitions)
    if not ok_:
        raise AgentError("PAYLOAD_EXTRACT_FAILED", "解包被中断或失败")

    files = []
    for name in want:
        f = out / f"{name}.img"
        if f.exists():
            files.append({"partition": name, "path": str(f), "size_mb": round(f.stat().st_size / 1048576, 2)})
    if not files:
        raise AgentError("PAYLOAD_EXTRACT_EMPTY", "解包完成但没有产出镜像文件",
                         "检查目标分区名是否正确")
    return {"source": loc["path"], "out_dir": str(out), "extracted": files}

def verify_rom(rom_path: str | Path, serial: str = "") -> dict[str, Any]:

    man = manifest(rom_path)
    text = man.get("metadata_text") or ""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" in line:
            k, _, v = line.partition("=")
            fields[k.strip()] = v.strip()

    post_build = fields.get("post-build", "")
    post_device = fields.get("post-device", "") or fields.get("pre-device", "")

    out: dict[str, Any] = {
        "rom": man["source"], "has_metadata": bool(fields),
        "post_build": post_build, "post_device": post_device,
        "device_build": "", "device_build_id": "", "device_incremental": "",
        "device_codename": "", "match": None, "warnings": [],
    }
    if not fields:
        out["warnings"].append("包内没有 META-INF/com/android/metadata，版本无法自动校验")
        return out

    if serial:
        for prop, key in (("ro.build.display.id", "device_build"),
                          ("ro.build.id", "device_build_id"),
                          ("ro.build.version.incremental", "device_incremental"),
                          ("ro.product.device", "device_codename")):
            code, val = adb("-s", serial, "shell", "getprop", prop, timeout=10)
            out[key] = val.strip() if code == 0 else ""

    rom_build = ""
    if "/" in post_build:
        seg = post_build.split("/")
        rom_build = seg[3].split(":")[0] if len(seg) > 3 else ""

    def same(a: str, b: str) -> bool:
        a, b = a.strip().lower(), b.strip().lower()
        return bool(a and b) and (a == b or a.startswith(b) or b.startswith(a))

    device_builds = [v for v in (out["device_build"], out["device_build_id"],
                                out["device_incremental"]) if v]
    if device_builds and rom_build:
        out["match"] = any(same(rom_build, d) for d in device_builds)
        if not out["match"]:
            out["warnings"].append(
                f"版本不匹配：包里是 {rom_build}，设备当前是 "
                f"{' / '.join(device_builds)}。用不匹配的镜像刷 Root 会卡开机")
    if post_device and out["device_codename"] and not same(post_device, out["device_codename"]):
        out["match"] = False
        out["warnings"].append(
            f"机型不匹配：包是给 {post_device} 的，设备是 {out['device_codename']}")
    return out
