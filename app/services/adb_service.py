import subprocess
import re
import socket
import struct
import time
import uuid
from typing import Dict, List, Tuple
from pathlib import Path

from app import get_bin_dir

ROOT_DIR = get_bin_dir()
BIN_DIR = ROOT_DIR

ADB_BIN = BIN_DIR / "adb.exe" if (BIN_DIR / "adb.exe").exists() else BIN_DIR / "adb"
FASTBOOT_BIN = BIN_DIR / "fastboot.exe" if (BIN_DIR / "fastboot.exe").exists() else BIN_DIR / "fastboot"

class AdbServerError(RuntimeError):
    pass

class _AdbServerClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 5037, timeout: float = 8.0):
        self._host = host
        self._port = int(port)
        self._timeout = float(timeout)

    def _connect(self) -> socket.socket:
        s = socket.create_connection((self._host, self._port), timeout=self._timeout)
        s.settimeout(self._timeout)
        return s

    @staticmethod
    def _encode_service(service: str) -> bytes:
        b = (service or "").encode("utf-8")
        return f"{len(b):04x}".encode("ascii") + b

    @staticmethod
    def _read_exact(sock: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise AdbServerError("adb server closed connection")
            buf.extend(chunk)
        return bytes(buf)

    def _read_status(self, sock: socket.socket) -> None:
        status = self._read_exact(sock, 4)
        if status == b"OKAY":
            return
        if status == b"FAIL":
            msg = self._read_string(sock)
            raise AdbServerError(msg or "adb server FAIL")
        raise AdbServerError(f"unexpected adb status: {status!r}")

    def _read_string(self, sock: socket.socket) -> str:
        ln_hex = self._read_exact(sock, 4)
        try:
            ln = int(ln_hex.decode("ascii"), 16)
        except Exception as e:
            raise AdbServerError(f"invalid length prefix: {ln_hex!r}") from e
        if ln <= 0:
            return ""
        data = self._read_exact(sock, ln)
        return data.decode("utf-8", errors="replace")

    def _request(self, service: str, *, timeout: float | None = None, expect_string: bool = True) -> str:
        s = self._connect()
        try:
            if timeout is not None:
                s.settimeout(float(timeout))
            s.sendall(self._encode_service(service))
            self._read_status(s)
            if not expect_string:
                return ""
            return self._read_string(s)
        finally:
            try:
                s.close()
            except Exception:
                pass

    def host_devices(self, *, timeout: float = 5.0) -> list[tuple[str, str]]:
        payload = self._request("host:devices", timeout=timeout, expect_string=True)
        out: list[tuple[str, str]] = []
        for line in (payload or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            out.append((parts[0].strip(), parts[1].strip()))
        return out

    def shell(self, serial: str, cmd: str, *, timeout: float = 20.0) -> str:
        s = self._connect()
        try:
            s.settimeout(float(timeout))
            s.sendall(self._encode_service(f"host:transport:{serial}"))
            self._read_status(s)
            s.sendall(self._encode_service(f"shell:{cmd}"))
            self._read_status(s)
            chunks: list[bytes] = []
            while True:
                try:
                    b = s.recv(64 * 1024)
                except socket.timeout:
                    break
                if not b:
                    break
                chunks.append(b)
            return b"".join(chunks).decode("utf-8", errors="ignore").strip()
        finally:
            try:
                s.close()
            except Exception:
                pass

    def _sync_open(self, serial: str, *, timeout: float = 30.0) -> socket.socket:
        s = self._connect()
        try:
            s.settimeout(float(timeout))
            s.sendall(self._encode_service(f"host:transport:{serial}"))
            self._read_status(s)
            s.sendall(self._encode_service("sync:"))
            self._read_status(s)
            return s
        except Exception:
            try:
                s.close()
            except Exception:
                pass
            raise

    @staticmethod
    def _sync_send_cmd(sock: socket.socket, cmd4: bytes, payload: bytes = b"") -> None:
        sock.sendall(cmd4 + struct.pack("<I", len(payload)) + payload)

    @staticmethod
    def _sync_recv_header(sock: socket.socket) -> tuple[bytes, int]:
        hdr = _AdbServerClient._read_exact(sock, 8)
        cmd4 = hdr[:4]
        ln = struct.unpack("<I", hdr[4:])[0]
        return cmd4, int(ln)

    def sync_list(self, serial: str, remote_dir: str, *, timeout: float = 20.0) -> list[dict]:
        s = self._sync_open(serial, timeout=timeout)
        try:
            self._sync_send_cmd(s, b"LIST", (remote_dir or "").encode("utf-8"))
            items: list[dict] = []
            while True:
                cmd4, ln = self._sync_recv_header(s)
                if cmd4 == b"DONE":
                    break
                if cmd4 == b"DENT":
                    dent = self._read_exact(s, 16 + ln)
                    mode, size, mtime = struct.unpack("<III", dent[:12])
                    name = dent[16:].decode("utf-8", errors="replace")
                    items.append({"name": name, "mode": int(mode), "size": int(size), "mtime": int(mtime)})
                    continue
                if cmd4 == b"FAIL":
                    msg = self._read_exact(s, ln).decode("utf-8", errors="replace")
                    raise AdbServerError(msg or "sync LIST fail")
                if ln > 0:
                    _ = self._read_exact(s, ln)
            return items
        finally:
            try:
                s.close()
            except Exception:
                pass

    def sync_pull_file(self, serial: str, remote: str, local: str, *, timeout: float = 600.0) -> None:
        s = self._sync_open(serial, timeout=timeout)
        try:
            self._sync_send_cmd(s, b"RECV", (remote or "").encode("utf-8"))
            with open(local, "wb") as f:
                while True:
                    cmd4, ln = self._sync_recv_header(s)
                    if cmd4 == b"DATA":
                        if ln:
                            f.write(self._read_exact(s, ln))
                        continue
                    if cmd4 == b"DONE":
                        break
                    if cmd4 == b"FAIL":
                        msg = self._read_exact(s, ln).decode("utf-8", errors="replace")
                        raise AdbServerError(msg or "sync RECV fail")
                    if ln:
                        _ = self._read_exact(s, ln)
        finally:
            try:
                s.close()
            except Exception:
                pass

    def sync_push_file(self, serial: str, local: str, remote: str, *, mode: int = 0o644, timeout: float = 600.0) -> None:
        s = self._sync_open(serial, timeout=timeout)
        try:
            r = (remote or "").encode("utf-8") + f",{int(mode)}".encode("utf-8")
            self._sync_send_cmd(s, b"SEND", r)
            with open(local, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    self._sync_send_cmd(s, b"DATA", chunk)
            self._sync_send_cmd(s, b"DONE", struct.pack("<I", int(time.time())))
            cmd4, ln = self._sync_recv_header(s)
            if cmd4 == b"OKAY":
                if ln:
                    _ = self._read_exact(s, ln)
                return
            if cmd4 == b"FAIL":
                msg = self._read_exact(s, ln).decode("utf-8", errors="replace")
                raise AdbServerError(msg or "sync SEND fail")
            if ln:
                _ = self._read_exact(s, ln)
            raise AdbServerError("unexpected sync response")
        finally:
            try:
                s.close()
            except Exception:
                pass

def _adb_server(timeout: float = 8.0) -> _AdbServerClient:
    return _AdbServerClient(timeout=timeout)

def _ensure_adb_server_running() -> bool:
    try:
        _adb_server(timeout=1.0).host_devices(timeout=1.0)
        return True
    except Exception:
        pass
    try:
        run_adb(["start-server"], timeout=6)
    except Exception:
        pass
    try:
        _adb_server(timeout=2.0).host_devices(timeout=2.0)
        return True
    except Exception:
        return False

def _silent_kwargs():
    try:
        import os as _os
        if _os.name == 'nt':
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            return {'startupinfo': si, 'creationflags': subprocess.CREATE_NO_WINDOW}
    except Exception:
        pass
    return {}

silent_popen_kwargs = _silent_kwargs

def _run(cmd: List[str], timeout: int = 8) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=timeout, **_silent_kwargs())
        return result.stdout.decode(errors='ignore')
    except subprocess.TimeoutExpired:
        return ""
    except FileNotFoundError:
        return ""
    except Exception:
        return ""

def _adb_bin() -> str:
    return str(ADB_BIN) if ADB_BIN.exists() else "adb"

def run_adb(args: List[str], timeout: int = 10, cwd: str = None) -> Tuple[int, str]:
    adb = _adb_bin()
    cmd = [adb] + list(args or [])
    try:
        kwargs = dict(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
        )
        if cwd:
            kwargs['cwd'] = cwd
        kwargs.update(_silent_kwargs())
        _t0 = time.time()
        r = subprocess.run(cmd, **kwargs)
        _elapsed_ms = (time.time() - _t0) * 1000.0
        try:
            from app.services import log_service
            log_service.log_command("adb", list(args or []), int(r.returncode),
                                    (r.stdout or '').strip(), _elapsed_ms, timeout)
        except Exception:
            pass
        return int(r.returncode), (r.stdout or '').strip()
    except subprocess.TimeoutExpired:
        _elapsed_ms = (time.time() - _t0) * 1000.0
        try:
            from app.services import log_service
            log_service.log_command("adb", list(args or []), 124, "timeout",
                                    _elapsed_ms, timeout)
        except Exception:
            pass
        return 124, 'timeout'
    except FileNotFoundError:
        try:
            from app.services import log_service
            log_service.log_command("adb", list(args or []), 127, "adb not found",
                                    0.0, timeout)
        except Exception:
            pass
        return 127, 'adb not found'
    except Exception as e:
        try:
            from app.services import log_service
            log_service.log_command("adb", list(args or []), 1, str(e),
                                    0.0, timeout)
        except Exception:
            pass
        return 1, str(e)

def adb_kill_server() -> Tuple[int, str]:
    return run_adb(['kill-server'], timeout=10)

def adb_start_server() -> Tuple[int, str]:
    return run_adb(['start-server'], timeout=10)

def list_devices() -> List[str]:
    try:
        _ensure_adb_server_running()
        devs = _adb_server(timeout=5.0).host_devices(timeout=5.0)
        result = [s for (s, st) in devs if st == "device"]
        if result:
            return result
    except Exception:
        pass

    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"

    max_retries = 2
    retry_delay = 0.3

    for attempt in range(max_retries):
        out = _run([adb, "devices"], timeout=5)
        if "daemon" in out.lower() and "start" in out.lower():
            if attempt < max_retries - 1:
                time.sleep(retry_delay)
                continue

        serials: List[str] = []
        for line in out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                serials.append(parts[0])

        if serials or attempt == max_retries - 1:
            return serials

        if attempt < max_retries - 1:
            time.sleep(retry_delay)

    return []

def list_all_devices() -> List[str]:

    return [s for s, _ in list_all_devices_with_mode()]

def list_all_devices_with_mode() -> List[Tuple[str, str]]:

    devices: List[Tuple[str, str]] = []
    seen: set = set()

    try:
        _ensure_adb_server_running()
        devs = _adb_server(timeout=3.0).host_devices(timeout=3.0)
        for s, st in devs:
            if st in ("device", "sideload") and s not in seen:
                mode = "sideload" if st == "sideload" else "system"
                devices.append((s, mode))
                seen.add(s)
    except Exception:
        pass

    if not devices:
        try:
            adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
            out = _run([adb, "devices"], timeout=3)
            for line in out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2 and parts[1] in ("device", "sideload"):
                    if parts[0] not in seen:
                        mode = "sideload" if parts[1] == "sideload" else "system"
                        devices.append((parts[0], mode))
                        seen.add(parts[0])
        except Exception:
            pass

    try:
        fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"
        out = _run([fb, "devices"], timeout=2)
        if out:
            for line in out.splitlines():
                line = line.strip()
                if not line or line.startswith("(bootloader)"):
                    continue
                parts = line.split()
                if parts and len(parts) >= 2:
                    fb_serial = parts[0]
                    if fb_serial not in seen:
                        state = parts[1].lower()
                        if "fastbootd" in state:
                            mode = "fastbootd"
                        elif "fastboot" in state:

                            try:
                                is_userspace = _fastboot(["getvar", "is-userspace"], timeout=2, serial=fb_serial)
                                mode = "fastbootd" if is_userspace and "yes" in is_userspace.lower() else "bootloader"
                            except Exception:
                                mode = "bootloader"
                        else:
                            mode = "bootloader"
                        devices.append((fb_serial, mode))
                        seen.add(fb_serial)
    except Exception:
        pass

    return devices

def _getprop(serial: str, key: str) -> str:
    if not serial:
        return ""
    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    return _run([adb, "-s", serial, "shell", "getprop", key], timeout=3)

def _getprop_batch(serial: str, keys: list) -> dict:

    if not serial or not keys:
        return {}
    try:
        parts = []
        for k in keys:
            parts.append('echo "\\x01{0}\\x01"; getprop "{0}"'.format(k))
        cmd = "; ".join(parts)
        out = adb_shell_serial(serial, cmd, timeout=10)
        result = {}
        current_key = None
        for line in out.splitlines():
            if "\x01" in line:

                stripped = line.strip("\x01\r\n ")
                if stripped in keys:
                    current_key = stripped
                    continue
            if current_key is not None:
                result[current_key] = line.strip()
                current_key = None

        for k in keys:
            result.setdefault(k, "")
        return result
    except Exception:
        return {k: _getprop(serial, k) for k in keys}

def _shell_batch(serial: str, commands: dict) -> dict:

    if not serial or not commands:
        return {}
    try:
        parts = []
        for tag, cmd in commands.items():
            parts.append('echo "\\x02{0}\\x02"; {1}'.format(tag, cmd))
        cmd = "; ".join(parts)
        out = adb_shell_serial(serial, cmd, timeout=15)
        result = {}
        current_tag = None
        buf = []
        for line in out.splitlines():
            if "\x02" in line:
                if current_tag is not None:
                    result[current_tag] = "\n".join(buf)
                stripped = line.strip("\x02\r\n ")
                current_tag = stripped if stripped in commands else None
                buf = []
            elif current_tag is not None:
                buf.append(line)
        if current_tag is not None:
            result[current_tag] = "\n".join(buf)
        for tag in commands:
            result.setdefault(tag, "")
        return result
    except Exception:
        return {tag: _shell(serial, cmd) for tag, cmd in commands.items()}

def _shell(serial: str, cmd: str) -> str:
    if not serial:
        return ""
    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    return _run([adb, "-s", serial, "shell", cmd], timeout=8)

def _detect_fastboot_mode(target_serial: str = "") -> Tuple[str, str]:

    fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"
    try:
        fb_out = _run([fb, "devices"], timeout=2)
    except Exception:
        fb_out = ""

    if not fb_out or not fb_out.strip():
        return ("", "")

    devices: List[Tuple[str, str]] = []
    for line in fb_out.strip().splitlines():
        line = line.strip()
        if not line or line.startswith("(bootloader)"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            devices.append((parts[0], parts[1].lower()))

    if not devices:
        return ("", "")

    matched = None
    if target_serial:
        for s, st in devices:
            if s == target_serial:
                matched = (s, st)
                break

    if matched is None:
        matched = devices[0]

    s, st = matched

    if "fastbootd" in st:
        return ("fastbootd", s)
    if "fastboot" in st:

        try:
            is_userspace = _fastboot(["getvar", "is-userspace"], timeout=2, serial=s)
            if is_userspace and "yes" in is_userspace.lower():
                return ("fastbootd", s)
        except Exception:
            pass
        return ("bootloader", s)

    try:
        is_userspace = _fastboot(["getvar", "is-userspace"], timeout=2, serial=s)
        if is_userspace and "yes" in is_userspace.lower():
            return ("fastbootd", s)
    except Exception:
        pass

    return ("bootloader", s)

def _fastboot(cmds: List[str], timeout: int = 5, serial: str = "") -> str:

    fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"
    full_cmds = [fb]
    if serial:
        full_cmds += ["-s", serial]
    full_cmds += cmds
    try:
        result = subprocess.run(
            full_cmds,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
            **_silent_kwargs(),
        )
        return result.stdout.decode(errors='ignore')
    except subprocess.TimeoutExpired:
        return ""
    except FileNotFoundError:
        return ""
    except Exception:
        return ""

def run_fastboot(args: List[str], timeout: int = 10) -> Tuple[int, str]:

    fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"
    cmd = [fb] + list(args or [])
    _t0 = time.time()
    try:
        r = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            **_silent_kwargs(),
        )
        _elapsed_ms = (time.time() - _t0) * 1000.0
        try:
            from app.services import log_service
            log_service.log_command("fastboot", list(args or []), int(r.returncode),
                                    (r.stdout or '').strip(), _elapsed_ms, timeout)
        except Exception:
            pass
        return int(r.returncode), (r.stdout or '').strip()
    except subprocess.TimeoutExpired:
        _elapsed_ms = (time.time() - _t0) * 1000.0
        try:
            from app.services import log_service
            log_service.log_command("fastboot", list(args or []), 124, "timeout",
                                    _elapsed_ms, timeout)
        except Exception:
            pass
        return 124, 'timeout'
    except FileNotFoundError:
        try:
            from app.services import log_service
            log_service.log_command("fastboot", list(args or []), 127, "fastboot not found",
                                    0.0, timeout)
        except Exception:
            pass
        return 127, 'fastboot not found'
    except Exception as e:
        _elapsed_ms = (time.time() - _t0) * 1000.0
        try:
            from app.services import log_service
            log_service.log_command("fastboot", list(args or []), 1, str(e),
                                    _elapsed_ms, timeout)
        except Exception:
            pass
        return 1, str(e)

def _read_sys_value(serial: str, paths: List[str]) -> int:
    for path in paths:
        cmd = f"if [ -f {path} ]; then cat {path}; fi"
        out = _shell(serial, cmd)
        val = (out or "").strip()
        if not val or "No such file" in val or "Permission denied" in val:
            continue
        try:
            return int(float(val))
        except Exception:
            continue
    return 0

def _parse_int(val) -> int:

    try:
        v = str(val or "").strip()
        if not v or "No such file" in v or "Permission denied" in v:
            return 0
        return int(float(v))
    except Exception:
        return 0

def _meminfo_value(meminfo: str, key: str) -> int:
    pattern = re.compile(rf"^{re.escape(key)}\s*:\s*(\d+)", re.MULTILINE)
    match = pattern.search(meminfo or "")
    if not match:
        return 0
    try:
        return int(match.group(1))
    except Exception:
        return 0

def _format_mem_size(kb: int) -> str:
    if kb <= 0:
        return "0 MB"
    gb = kb / (1024 * 1024)
    if gb >= 1:
        return f"{gb:.1f} GB"
    mb = kb / 1024
    return f"{mb:.0f} MB"

def _harmonize_capacity_pair(rated: int, full: int) -> Tuple[int, int]:
    if rated <= 0 or full <= 0:
        return rated, full
    if rated <= full:
        smaller, larger = rated, full
        swap = False
    else:
        smaller, larger = full, rated
        swap = True
    while larger / max(1, smaller) >= 8 and smaller < 10 ** 9:
        smaller *= 10
    if swap:
        return larger, smaller
    return smaller, larger

def _format_capacity(uah: int) -> str:
    if uah <= 0:
        return ""
    mah = uah / 1000
    if mah >= 1000:
        return f"{mah:,.0f} mAh"
    if mah >= 100:
        return f"{mah:.0f} mAh"
    return f"{mah:.1f} mAh"

def detect_connection_mode() -> Tuple[str, str]:

    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    found_serial = ""
    

    max_retries = 2
    for attempt in range(max_retries):

        out = ""
        try:
            _ensure_adb_server_running()
            devs = _adb_server(timeout=2.0).host_devices(timeout=2.0)
            out = "List of devices attached\n" + "\n".join([f"{s}\t{st}" for (s, st) in devs])
        except Exception:
            out = ""
        if not out:
            out = _run([adb, "devices"], timeout=2)
        
        if out:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            start = 1 if lines and lines[0].lower().startswith("list of devices") else 0
            for line in lines[start:]:
                if line.startswith("*"):
                    continue
                parts = line.split()
                if not parts:
                    continue
                serial = parts[0]
                state = parts[1] if len(parts) > 1 else ""
                found_serial = serial
                if state == "device":
                    return ("system", serial)
                if state == "sideload":
                    return ("sideload", serial)
                if state in ("offline", "unauthorized"):
                    return ("offline", serial)
        

        if not found_serial and attempt < max_retries - 1:
            time.sleep(0.3)

    fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"

    out = _run([fb, "devices"], timeout=2)
    if out:
        lines = [line.strip() for line in out.splitlines() if line.strip()]
        for line in lines:
            parts = line.split()
            if not parts:
                continue
            serial = parts[0]
            if serial.lower().startswith("(bootloader)"):
                continue

            state = parts[1].lower() if len(parts) >= 2 else ""
            if "fastbootd" in state:
                return ("fastbootd", serial)
            if "fastboot" in state:

                try:
                    is_userspace = _fastboot(["getvar", "is-userspace"], timeout=2, serial=serial)
                    if is_userspace and "yes" in is_userspace.lower():
                        return ("fastbootd", serial)
                except Exception:
                    pass
                return ("bootloader", serial)

    try:
        port_mode, port_id = _detect_special_port_mode()
        if port_mode != "none":
            return (port_mode, port_id)
    except Exception:
        pass

    return ("none", found_serial)

def _detect_special_port_mode() -> Tuple[str, str]:


    ps_script = r"""
$ErrorActionPreference = 'SilentlyContinue'
$items = @()
$items += Get-CimInstance Win32_SerialPort | Select-Object DeviceID, Name, PNPDeviceID
$items += Get-CimInstance Win32_PnPEntity | Where-Object {
    $_.Name -match '\(COM\d+\)' -or $_.Caption -match '\(COM\d+\)'
} | Select-Object @{Name='DeviceID';Expression={
    if ($_.Name -match '\((COM\d+)\)') { $matches[1] }
    elseif ($_.Caption -match '\((COM\d+)\)') { $matches[1] }
    else { '' }
}}, @{Name='Name';Expression={
    if ($_.Name) { $_.Name } elseif ($_.Caption) { $_.Caption } else { '' }
}}, PNPDeviceID
$items | ForEach-Object {
    $dev = [string]$_.DeviceID
    $name = [string]$_.Name
    $pnp = [string]$_.PNPDeviceID
    if ($dev) { Write-Output ($dev + '|' + $name + '|' + $pnp) }
}
"""
    cmd = ["powershell", "-NoProfile", "-Command", ps_script]
    out = _run(cmd, timeout=4)
    if not out:
        return ("none", "")

    seen: set[tuple[str, str]] = set()
    for raw in out.splitlines():
        line = (raw or "").strip()
        if not line:
            continue
        parts = line.split("|", 2)
        com = (parts[0].strip() if len(parts) > 0 else "")
        name = (parts[1].strip() if len(parts) > 1 else "")
        pnp = (parts[2].strip() if len(parts) > 2 else "")
        if not re.match(r"^COM\d+$", com, re.IGNORECASE):
            continue
        key = (com.upper(), name)
        if key in seen:
            continue
        seen.add(key)

        text = f"{name} {pnp}".lower()
        text = text.replace("_", "-")

        if (
            "9008" in text
            or "qdloader" in text
            or "qualcomm hs-usb" in text
            or "qualcomm usb" in text
            or "emergency download" in text
            or ("qualcomm" in text and "edl" in text)
        ):
            return ("edl", com)

        if (
            ("mediatek" in text or "mtk" in text)
            and (
                "preloader" in text
                or "brom" in text
                or "vcom" in text
                or "usb port" in text
                or "download port" in text
            )
        ):
            return ("brom", com)

    return ("none", "")

def get_device_info(serial: str) -> Dict[str, str]:
    info: Dict[str, str] = {}
    def add(k, v):
        if v is None:
            v = ""
        info[k] = v.strip()

    add("serial", serial)

    prop_keys = [
        "ro.product.brand", "ro.product.model", "ro.product.device",
        "ro.product.name", "ro.build.version.release", "ro.build.version.sdk",
        "ro.build.version.vndk", "ro.build.display.id", "ro.build.fingerprint",
        "ro.bootloader", "gsm.version.baseband", "ro.hardware",
        "ro.product.cpu.abi", "ro.product.cpu.abi2",
        "ro.boot.slot_suffix", "ro.boot.slot",
        "ro.boot.vbmeta.device_state", "ro.boot.flash.locked",
        "ro.boot.verifiedbootstate", "ro.debuggable", "ro.oem_unlock_supported",
        "ro.serialno", "ro.sf.lcd_density",
    ]
    props = _getprop_batch(serial, prop_keys)
    g = lambda k: props.get(k, "")

    add("brand", g("ro.product.brand"))
    add("model", g("ro.product.model"))
    add("device", g("ro.product.device"))
    add("product", g("ro.product.name"))
    add("android_version", g("ro.build.version.release"))
    add("sdk", g("ro.build.version.sdk"))
    add("vndk", g("ro.build.version.vndk"))
    add("build_display", g("ro.build.display.id"))
    add("fingerprint", g("ro.build.fingerprint"))
    add("bootloader", g("ro.bootloader"))
    add("baseband", g("gsm.version.baseband"))

    shell_cmds = {
        "battery": "dumpsys battery",
        "cpuinfo": "cat /proc/cpuinfo",
        "df": "df -h /data | tail -n 1",
        "meminfo": "cat /proc/meminfo",
        "kernel": "uname -r",
        "uptime": "cat /proc/uptime",
        "wm_size": "wm size",
        "wm_density": "wm density",
        "su": "which su",
        "magisk": "which magisk",
        "sys_mount": "mount | grep ' /system ' | grep rw",
        "sys_charge_full_design": "cat /sys/class/power_supply/battery/charge_full_design 2>/dev/null || cat /sys/class/power_supply/BAT0/charge_full_design 2>/dev/null",
        "sys_charge_full": "cat /sys/class/power_supply/battery/charge_full 2>/dev/null || cat /sys/class/power_supply/BAT0/charge_full 2>/dev/null",
        "sys_mmc_type": "cat /sys/block/mmcblk0/device/type 2>/dev/null || cat /sys/block/mmcblk1/device/type 2>/dev/null",
        "sys_sda_type": "cat /sys/block/sda/device/type 2>/dev/null || cat /sys/block/sdb/device/type 2>/dev/null",
        "sys_sda_exists": "ls /sys/block/sda 2>/dev/null",
        "sys_mmc_exists": "ls /sys/block/mmcblk0 2>/dev/null",
    }
    sh = _shell_batch(serial, shell_cmds)
    s = lambda t: sh.get(t, "")

    battery_dump = s("battery")
    battery_level = ""
    for line in battery_dump.splitlines():
        line = line.strip()
        if line.lower().startswith("level:"):
            battery_level = line.split(":", 1)[-1].strip()
            break
    add("battery", battery_level)

    cpu_model = ""
    cpuinfo = s("cpuinfo")
    if cpuinfo:
        for line in cpuinfo.splitlines():
            line = line.strip()
            if line.startswith("Hardware"):
                cpu_model = line.split(":", 1)[-1].strip()
                break
            elif line.startswith("Processor") and not cpu_model:
                cpu_model = line.split(":", 1)[-1].strip()
    if not cpu_model:
        cpu_model = g("ro.hardware")
    if not cpu_model:
        soc_id = _read_sys_value(serial, [
            "/sys/devices/system/cpu/soc0/serial_number",
            "/sys/devices/system/cpu/soc0/family",
            "/sys/devices/system/cpu/soc0/id"
        ])
        if soc_id:
            cpu_model = str(soc_id)
    if not cpu_model:
        dmesg = _shell(serial, "dmesg | grep -i 'cpu\\|processor\\|soc' | head -5")
        if dmesg:
            for line in dmesg.splitlines():
                if any(keyword in line.lower() for keyword in ["mt", "snapdragon", "qualcomm", "mediatek", "dimensity"]):
                    match = re.search(r'(MT\d+\w*|SDM\d+\w*|SM\d+\w*|Snapdragon\s+\w+|Dimensity\s+\d+\w*)', line, re.IGNORECASE)
                    if match:
                        cpu_model = match.group(1)
                        break
    if not cpu_model:
        cpu_abi = g("ro.product.cpu.abi")
        cpu_abi2 = g("ro.product.cpu.abi2")
        cpu_model = cpu_abi
        if cpu_abi2 and cpu_abi2 != cpu_abi:
            cpu_model = f"{cpu_abi} ({cpu_abi2})"
    add("cpu_info", cpu_model or "Unknown")

    rated_capacity = _parse_int(s("sys_charge_full_design"))
    full_capacity = _parse_int(s("sys_charge_full"))
    if rated_capacity and full_capacity:
        rated_capacity, full_capacity = _harmonize_capacity_pair(rated_capacity, full_capacity)
        health_pct = max(0, min(100, int(full_capacity / rated_capacity * 100)))
        add("battery_health_percent", str(health_pct))
    if rated_capacity:
        add("battery_rated_capacity", _format_capacity(rated_capacity))
    if full_capacity:
        add("battery_full_capacity", _format_capacity(full_capacity))

    add("storage_data", s("df"))

    meminfo = s("meminfo")
    mem_total = _meminfo_value(meminfo, "MemTotal")
    mem_available = _meminfo_value(meminfo, "MemAvailable")
    if not mem_available:
        mem_available = _meminfo_value(meminfo, "MemFree")
    if mem_total > 0:
        used = max(0, mem_total - (mem_available or 0))
        percent = int(used / mem_total * 100) if mem_total else 0
        percent = max(0, min(100, percent))
        detail = f"已用 {_format_mem_size(used)} / 总 {_format_mem_size(mem_total)}"
        add("memory_percent", str(percent))
        add("memory_summary", detail)

    kern = s("kernel")
    if not kern:
        kern = _shell(serial, "cat /proc/version")
    add("kernel", kern)

    slot_suffix = g("ro.boot.slot_suffix").strip()
    slot = g("ro.boot.slot").strip()
    cur_slot = (slot or slot_suffix.replace("_", "")).strip()
    add("current_slot", cur_slot)

    vb_state = g("ro.boot.vbmeta.device_state").strip()
    flash_locked = g("ro.boot.flash.locked").strip()
    verified_boot = g("ro.boot.verifiedbootstate").strip()
    unlock_enable = g("ro.debuggable").strip()

    unlocked = "unknown"
    if vb_state:
        unlocked = "unlocked" if vb_state.lower() == "unlocked" else "locked"
    elif flash_locked:
        unlocked = "unlocked" if flash_locked == "0" else "locked"
    elif verified_boot:
        vb = verified_boot.lower()
        if vb in ("orange", "yellow"):
            unlocked = "unlocked"
        elif vb == "green":
            unlocked = "locked"
    elif unlock_enable == "1":
        unlocked = "unlocked"
    add("bootloader_unlock", unlocked)

    add("codename", g("ro.product.device"))

    device_serial = g("ro.serialno")
    if not device_serial:
        device_serial = _shell(serial, "cat /proc/cmdline | tr ' ' '\\n' | grep androidboot.serialno | cut -d'=' -f2")
    add("device_serial", device_serial.strip() if device_serial else "")

    uptime = s("uptime")
    if uptime:
        try:
            uptime_seconds = float(uptime.split()[0])
        except (ValueError, IndexError):
            uptime_seconds = 0.0
        days = int(uptime_seconds // 86400)
        hours = int((uptime_seconds % 86400) // 3600)
        minutes = int((uptime_seconds % 3600) // 60)
        if days > 0:
            uptime_str = f"{days}天 {hours}小时 {minutes}分钟"
        elif hours > 0:
            uptime_str = f"{hours}小时 {minutes}分钟"
        else:
            uptime_str = f"{minutes}分钟"
        add("uptime", uptime_str)
    else:
        add("uptime", "")

    wm = s("wm_size")
    if wm and "Physical size:" in wm:
        resolution = wm.split("Physical size:")[1].strip()
        add("resolution", resolution)
    else:
        add("resolution", "")

    density = g("ro.sf.lcd_density")
    if not density:
        wm_density = s("wm_density")
        if wm_density and "Physical density:" in wm_density:
            density = wm_density.split("Physical density:")[1].strip()
    add("display_density", density)

    emmc = s("sys_mmc_type")
    ufs = s("sys_sda_type")
    storage_type = ""
    if emmc and "mmc" in emmc.lower():
        storage_type = "eMMC"
    elif ufs and "ufs" in ufs.lower():
        storage_type = "UFS"
    else:
        if s("sys_sda_exists"):
            storage_type = "UFS"
        elif s("sys_mmc_exists"):
            storage_type = "eMMC"
    add("storage_type", storage_type)

    root_status = "未检测到"
    su_check = s("su")
    if su_check and su_check.strip():
        root_status = "已Root"
    else:
        magisk = s("magisk")
        if magisk and magisk.strip():
            root_status = "已Root (Magisk)"
        else:
            system_rw = s("sys_mount")
            if system_rw and system_rw.strip():
                root_status = "已Root"
    add("root_status", root_status)

    return info

def reboot_to(target: str, serial: str = "") -> Tuple[bool, str]:

    target = (target or "").strip().lower()
    if target not in ("bootloader", "recovery", "fastbootd", "system", "edl"):
        return False, f"不支持的目标: {target}"

    target_serial = (serial or "").strip()
    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    fb = str(FASTBOOT_BIN) if FASTBOOT_BIN.exists() else "fastboot"

    def _ok(msg: str):
        return True, msg

    def _fail(msg: str):
        return False, msg

    mode = "none"
    detected_serial = ""

    if target_serial:

        try:
            _ensure_adb_server_running()
            devs = _adb_server(timeout=2.0).host_devices(timeout=2.0)
            for s, st in devs:
                if s == target_serial:
                    if st == "device":
                        mode = "system"
                    elif st == "sideload":
                        mode = "sideload"
                    elif st in ("offline", "unauthorized"):
                        mode = "offline"
                    else:
                        mode = "system"
                    detected_serial = target_serial
                    break
        except Exception:
            pass

        if mode in ("none", ""):
            try:
                fb_mode, fb_serial = _detect_fastboot_mode(target_serial)
                if fb_mode:
                    mode = fb_mode
                    detected_serial = fb_serial
            except Exception:
                pass
    else:

        mode, detected_serial = detect_connection_mode()

    serial = target_serial or detected_serial

    if mode == "none" or not (serial or mode in ("fastbootd", "bootloader")):
        return _fail("未检测到已连接设备")

    use_serial_flag = bool(serial) and mode in ("system", "sideload")

    if mode in ("system", "sideload"):

        adb_cmd = [adb]
        if use_serial_flag:
            adb_cmd += ["-s", serial]
        if target == "system":
            out = _run(adb_cmd + ["reboot"])
            return _ok(out or "已重启到系统")
        if target == "bootloader":
            out = _run(adb_cmd + ["reboot", "bootloader"])
            return _ok(out or "正在重启到 Bootloader")
        if target == "fastbootd":
            out = _run(adb_cmd + ["reboot", "fastboot"])
            return _ok(out or "正在重启到 FastbootD")
        if target == "recovery":
            out = _run(adb_cmd + ["reboot", "recovery"])
            return _ok(out or "正在重启到 Recovery")
        if target == "edl":

            out = _run(adb_cmd + ["reboot", "edl"])
            if out:
                return _ok(out)
            return _ok("已尝试通过 ADB 进入 EDL（是否成功取决于设备支持）")

    if mode in ("fastbootd", "bootloader"):

        fb_cmd = [fb]
        if serial:
            fb_cmd += ["-s", serial]
        if target == "system":
            out = _run(fb_cmd + ["reboot"], timeout=10)
            return _ok(out or "正在重启到系统")
        if target == "bootloader":
            out = _run(fb_cmd + ["reboot-bootloader"], timeout=10) if mode != "bootloader" else ""
            return _ok(out or "已在 Bootloader 或正在进入 Bootloader")
        if target == "fastbootd":

            out = _run(fb_cmd + ["reboot", "fastboot"], timeout=10)
            return _ok(out or "正在重启到 FastbootD")
        if target == "recovery":

            out = _run(fb_cmd + ["reboot", "recovery"], timeout=10)
            if out:
                return _ok(out)

            out2 = _run(fb_cmd + ["oem", "reboot-recovery"], timeout=10)
            return _ok(out2 or "已尝试进入 Recovery（是否成功取决于设备支持）")
        if target == "edl":

            out = _run(fb_cmd + ["oem", "edl"], timeout=10)
            if out:
                return _ok(out)
            out2 = _run(fb_cmd + ["edl"], timeout=10)
            return _ok(out2 or "已尝试进入 EDL（是否成功取决于设备支持）")

    return _fail("未能执行重启命令")

def list_dir(path: str, serial: str = "") -> Tuple[List[Dict[str, str]], str]:

    p = path or "/"
    try:
        if not serial:
            serials = list_devices()
            serial = serials[0] if serials else ""
        if serial and _ensure_adb_server_running():

            out = _adb_server(timeout=6.0).shell(serial, f"sh -c \"ls -1p '{p}' 2>/dev/null || toybox ls -1p '{p}' 2>/dev/null\"", timeout=6.0)
            if out and ("No such file" not in out) and ("Permission denied" not in out):
                items: List[Dict[str, str]] = []
                import re as _re
                for line in (out or "").splitlines():
                    name = (line or "").strip()
                    if not name:
                        continue
                    is_dir = name.endswith('/')
                    if is_dir:
                        name = name[:-1]

                    name = _re.sub(r'\\(.)', r'\1', name)
                    items.append({"name": name, "size": "-", "type": ("dir" if is_dir else "file")})
                return items, ""

            entries = _adb_server(timeout=10.0).sync_list(serial, p, timeout=10.0)
            items2: List[Dict[str, str]] = []
            for e in entries:
                name = (e.get("name") or "").strip()
                if not name or name in (".", ".."): 
                    continue
                mode = int(e.get("mode") or 0)
                is_dir = bool(mode & 0o040000)
                items2.append({"name": name, "size": str(e.get("size") or "-"), "type": ("dir" if is_dir else "file")})
            return items2, ""
    except Exception:
        pass

    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    out = _run([adb, "shell", "ls", "-l", p], timeout=10)
    if out is None:
        out = ""
    if not out.strip():

        out2 = _run([adb, "shell", "ls", p], timeout=10)
        if not out2.strip():
            return [], f"无法列出目录：{p}（设备未连接或权限不足）"
        items: List[Dict[str, str]] = []
        for line in out2.split():
            if not line:
                continue
            items.append({"name": line.strip(), "size": "-", "type": "file"})
        return items, ""
    items: List[Dict[str, str]] = []
    for line in out.splitlines():
        s = line.strip()
        if not s or s.startswith("total "):
            continue

        parts = s.split()
        try:
            perm = parts[0]
            is_dir = perm.startswith('d')

            size = "-"
            for tok in parts[1:6]:
                if tok.isdigit():
                    size = tok
            name = parts[-1]
            items.append({"name": name, "size": size, "type": ("dir" if is_dir else "file")})
        except Exception:

            items.append({"name": s, "size": "-", "type": "file"})
    return items, ""

def _adb_shell(args: List[str], timeout: int = 20, serial: str = "") -> str:
    try:
        if not serial:
            serials = list_devices()
            serial = serials[0] if serials else ""
        if serial and _ensure_adb_server_running():
            cmd = " ".join([str(x) for x in (args or [])])
            return _adb_server(timeout=float(timeout)).shell(serial, cmd, timeout=float(timeout))
    except Exception:
        pass
    adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
    return _run([adb, "shell"] + args, timeout=timeout)

def _sh_quote(s: str) -> str:
    t = str(s or "")
    if not t:
        return "''"
    if "'" not in t:
        return f"'{t}'"

    return "'" + t.replace("'", "'\"'\"'") + "'"

def adb_shell_serial(serial: str, args: List[str] | str, timeout: int = 20) -> str:

    try:
        if not serial:
            return ""
        _ensure_adb_server_running()
        if isinstance(args, str):
            cmd = args
        else:
            cmd = " ".join([_sh_quote(x) for x in (args or [])])
        return _adb_server(timeout=float(timeout)).shell(serial, cmd, timeout=float(timeout))
    except Exception:
        adb = str(ADB_BIN) if ADB_BIN.exists() else "adb"
        if isinstance(args, str):
            return _run([adb, "-s", serial, "shell", args], timeout=timeout)
        return _run([adb, "-s", serial, "shell"] + list(args or []), timeout=timeout)

def adb_pm_path(serial: str, pkg: str, timeout: int = 6) -> str:
    out = adb_shell_serial(serial, ["pm", "path", str(pkg or "").strip()], timeout=timeout)
    remote = ""
    for line in (out or "").splitlines():
        s = (line or "").strip()
        if s.startswith("package:"):
            remote = s.split(":", 1)[1].strip()
            break
    return remote

def adb_pull_file_serial(serial: str, remote: str, local: str, timeout: int = 600) -> Tuple[bool, str]:
    try:
        if not serial:
            return False, "未检测到设备"
        _ensure_adb_server_running()
        _adb_server(timeout=float(timeout)).sync_pull_file(serial, remote, local, timeout=float(timeout))
        return True, "完成"
    except Exception as e:
        try:
            code, out = run_adb(["-s", serial, "pull", remote, local], timeout=timeout)
            if code != 0:
                return False, out or str(e)
            return True, out or "完成"
        except Exception:
            return False, str(e)

def adb_install_apk(serial: str, apk_path: str, *, reinstall: bool = False, downgrade: bool = False, timeout: int = 600) -> Tuple[bool, str]:

    p = str(apk_path or "").strip()
    if not p:
        return False, "APK 路径为空"
    try:
        if not serial:
            return False, "未检测到设备"
        _ensure_adb_server_running()

        remote = f"/data/local/tmp/{uuid.uuid4().hex}.apk"
        _adb_server(timeout=float(timeout)).sync_push_file(serial, p, remote, timeout=float(timeout))

        flags: list[str] = []
        if reinstall:
            flags.append("-r")
        if downgrade:
            flags.append("-d")

        cmd = ["pm", "install"] + flags + [remote]
        out = adb_shell_serial(serial, cmd, timeout=timeout)
        ok = ("Success" in (out or "")) and ("Failure" not in (out or ""))

        try:
            adb_shell_serial(serial, ["rm", "-f", remote], timeout=10)
        except Exception:
            pass
        return ok, (out or "").strip()
    except Exception as e:
        return False, str(e)

def is_dir(path: str, serial: str = "") -> bool:
    out = _adb_shell([f"[ -d {_sh_quote(path)} ] && echo d || echo f"], timeout=6, serial=serial)
    return out.strip().startswith('d')

def mkdir_p(path: str, serial: str = "") -> Tuple[bool, str]:
    out = _adb_shell([f"mkdir -p {_sh_quote(path)}"], timeout=8, serial=serial)
    ok = True if (out is None or out.strip() == "") else False
    return ok, out or ""

def delete_path(path: str, serial: str = "") -> Tuple[bool, str]:
    out = _adb_shell([f"rm -rf {_sh_quote(path)} && echo __OK__"], timeout=20, serial=serial)
    if "__OK__" in (out or ""):
        return True, ""
    return False, (out or "删除失败").strip()

def move_path(src: str, dst_dir: str, serial: str = "") -> Tuple[bool, str]:

    src_parent = src.rsplit('/', 1)[0] if '/' in src else ''
    if src_parent == dst_dir:
        return True, ""
    mkdir_p(dst_dir, serial=serial)
    out = _adb_shell([f"mv {_sh_quote(src)} {_sh_quote(dst_dir)}/ && echo __OK__"], timeout=30, serial=serial)
    if "__OK__" in (out or ""):
        return True, ""
    return False, (out or "移动失败").strip()

def copy_path(src: str, dst_dir: str, serial: str = "") -> Tuple[bool, str]:
    mkdir_p(dst_dir, serial=serial)
    out = _adb_shell([f"cp -r {_sh_quote(src)} {_sh_quote(dst_dir)}/ && echo __OK__ || toybox cp -r {_sh_quote(src)} {_sh_quote(dst_dir)}/ && echo __OK__"], timeout=120, serial=serial)
    if "__OK__" in (out or ""):
        return True, ""
    return False, (out or "复制失败").strip()

def rename_path(src: str, new_name: str, serial: str = "") -> Tuple[bool, str]:
    parent = src.rsplit('/', 1)[0] if '/' in src else '/'
    dst = parent + '/' + new_name
    out = _adb_shell([f"mv {_sh_quote(src)} {_sh_quote(dst)} && echo __OK__"], timeout=15, serial=serial)
    if "__OK__" in (out or ""):
        return True, ""
    return False, (out or "重命名失败").strip()

def stat_path(path: str, serial: str = "") -> dict:

    info: dict = {"path": path}

    q = _sh_quote(path)
    s = _adb_shell(["sh", "-c", f"stat -c '%F|%s|%a|%U|%G|%y' {q} || toybox stat -c '%F|%s|%a|%U|%G|%y' {q}"], timeout=8, serial=serial)
    if s and '|' in s:
        try:
            ftype, size, perm, user, group, mtime = s.strip().split('|', 5)
            info.update({"type": ftype, "size": size, "perm": perm, "user": user, "group": group, "mtime": mtime})
            return info
        except Exception:
            pass

    ls = _adb_shell(["ls", "-ld", _sh_quote(path)], timeout=6, serial=serial)
    info["raw_ls"] = ls
    du = _adb_shell(["du", "-s", _sh_quote(path)], timeout=10, serial=serial)
    info["raw_du"] = du
    return info

def pull_path(remote: str, local_dest: str, serial: str = "") -> Tuple[bool, str]:

    if not serial:
        serials = list_devices()
        serial = serials[0] if serials else ""
    if not serial:
        return False, "未检测到设备"

    try:
        import os as _os
        local_parent = _os.path.dirname(local_dest) or "."
        _os.makedirs(local_parent, exist_ok=True)
    except Exception:
        pass

    code, out = run_adb(["-s", serial, "pull", remote, local_dest], timeout=3600)
    if code == 0:
        return True, out or "完成"
    return False, out or "拉取失败"

def push_path(local_path: str, remote_dir: str, serial: str = "") -> Tuple[bool, str]:

    if not serial:
        serials = list_devices()
        serial = serials[0] if serials else ""
    if not serial:
        return False, "未检测到设备"

    lp = Path(local_path)
    if not lp.exists():
        return False, "本地文件不存在"

    r = remote_dir or '/storage/emulated/0'
    try:
        mkdir_p(r)
    except Exception:
        pass
    if lp.is_dir():

        target = r.rstrip('/')
    else:

        target = r.rstrip('/') + '/' + lp.name

    cwd = str(lp.parent) if lp.is_file() else str(lp.parent)
    push_name = lp.name

    code, out = run_adb(
        ["-s", serial, "push", push_name, target],
        timeout=3600,
        cwd=cwd,
    )
    if code == 0:
        return True, out or "完成"
    return False, out or "推送失败"

def _mode_cn(mode: str) -> str:
    mapping = {
        "system": "系统",
        "sideload": "Sideload",
        "fastbootd": "FastbootD",
        "bootloader": "Bootloader",
        "edl": "9008 (EDL)",
        "brom": "BROM",
        "offline": "离线",
        "none": "未连接",
    }
    return mapping.get(mode, mode or "未知")

def connection_summary(serial: str = "") -> Dict[str, str]:
    target_serial = str(serial or "").strip()
    if target_serial:

        mode = "none"
        try:
            devs = _adb_server(timeout=2.0).host_devices(timeout=2.0)
            for s, st in devs:
                if s == target_serial:
                    if st == "device":
                        mode = "system"
                    elif st == "sideload":
                        mode = "sideload"
                    elif st in ("offline", "unauthorized"):
                        mode = "offline"
                    else:
                        mode = "system"
                    break
        except Exception:
            pass

        if mode in ("none", ""):
            try:
                fb_mode, fb_serial = _detect_fastboot_mode(target_serial)
                if fb_mode:
                    mode = fb_mode
                    target_serial = fb_serial
            except Exception:
                pass
        serial = target_serial
    else:
        mode, serial = detect_connection_mode()
    cn = _mode_cn(mode)
    serial = serial or ""
    summary: Dict[str, str] = {
        "mode": mode,
        "serial": serial,
        "connected": mode in ("system", "sideload", "fastbootd", "bootloader", "edl", "brom"),
        "status_conn": "",
        "status_mode": "",
        "status_line": "",
        "status_color": "#86909c",
        "banner_state": "disconnected",
    }
    if mode in ("system", "sideload"):
        summary["status_conn"] = f"设备：已连接（{cn}）"
        summary["status_mode"] = f"模式：{cn}"
        summary["status_line"] = f"已连接：{cn}"
        summary["status_color"] = "#00b42a"
        summary["banner_state"] = "connected"
    elif mode in ("fastbootd", "bootloader"):
        summary["status_conn"] = f"设备：已连接（{cn}）"
        summary["status_mode"] = f"模式：{cn}"
        summary["status_line"] = f"已连接：{cn}"
        summary["status_color"] = "#00b42a"
        summary["banner_state"] = "connected"
    elif mode in ("edl", "brom"):

        port = f"（{serial}）" if serial else ""
        summary["status_conn"] = f"设备：已连接（端口{port}）"
        summary["status_mode"] = f"模式：{cn}"
        summary["status_line"] = f"已连接：{cn}{port}"
        summary["status_color"] = "#fa8c16"
        summary["banner_state"] = "connected"
    elif mode == "offline":
        summary["status_conn"] = "设备：已连接但未授权"
        summary["status_mode"] = "模式：离线"
        summary["status_line"] = "设备已连接但离线/未授权，请在手机上授权 USB 调试"
        summary["status_color"] = "#ff4d4f"
        summary["banner_state"] = "disconnected"
    else:
        summary["status_conn"] = "设备：未连接"
        summary["status_mode"] = "模式：未知"
        summary["status_line"] = "未发现已连接设备"
        summary["status_color"] = "#86909c"
        summary["banner_state"] = "disconnected"
    return summary

_overall_cache: dict = {}
_overall_cache_ts: dict = {}
_OVERALL_TTL = 3.0

def collect_overall_info(serial: str = "") -> Dict[str, str]:

    _key = str(serial or "").strip()
    _now = time.monotonic()
    try:
        if _key in _overall_cache and (_now - _overall_cache_ts.get(_key, 0)) < _OVERALL_TTL:
            return dict(_overall_cache[_key])
    except Exception:
        pass

    target_serial = _key
    if target_serial:

        mode = "none"
        online_devs: List[tuple] = []
        try:
            online_devs = _adb_server(timeout=2.0).host_devices(timeout=2.0)
            for s, st in online_devs:
                if s == target_serial:
                    if st == "device":
                        mode = "system"
                    elif st == "sideload":
                        mode = "sideload"
                    elif st in ("offline", "unauthorized"):
                        mode = "offline"
                    else:
                        mode = "system"
                    break
        except Exception:
            pass

        if mode in ("none", ""):
            try:
                fb_mode, fb_serial = _detect_fastboot_mode(target_serial)
                if fb_mode:
                    mode = fb_mode
                    target_serial = fb_serial
            except Exception:
                pass

        if mode in ("none", "offline", ""):
            cn = _mode_cn(mode) if mode else "已断开"
            return {
                "connection_status": mode or "none",
                "serial": target_serial,
                "connected": False,
                "status_conn": f"设备：{cn}",
                "status_mode": f"模式：{cn}",
                "status_line": f"已断开：{target_serial}",
                "status_color": "#86909c",
                "banner_state": "disconnected",
            }

        summary = connection_summary()
        summary["mode"] = mode
        summary["serial"] = target_serial
        summary["connected"] = mode in ("system", "sideload", "fastbootd", "bootloader", "edl", "brom")
        cn = _mode_cn(mode)
        if mode in ("system", "sideload", "fastbootd", "bootloader"):
            summary["status_conn"] = f"设备：已连接（{cn}）"
            summary["status_mode"] = f"模式：{cn}"
            summary["status_line"] = f"已连接：{cn}"
            summary["status_color"] = "#00b42a"
            summary["banner_state"] = "connected"
    else:
        summary = connection_summary()
    mode = summary["mode"]
    serial = summary["serial"]
    info: Dict[str, str] = {"connection_status": mode, "serial": serial}
    if mode in ("system", "sideload") and serial:
        try:
            dev = get_device_info(serial)
            info.update(dev)
        except Exception:
            pass
    elif mode in ("fastbootd", "bootloader"):

        def clean_fastboot_output(output):

            if not output:
                return output
            

            lines = output.strip().split('\n')
            if not lines:
                return output
                
            first_line = lines[0].strip()
            

            clean_output = first_line.replace("(bootloader) ", "")
            

            if 'finish' in clean_output.lower():
                finish_pos = clean_output.lower().find('finish')
                clean_output = clean_output[:finish_pos].strip()
            
            return clean_output
        
        prod = _fastboot(["getvar", "product"], timeout=2, serial=target_serial) or ""
        prod = clean_fastboot_output(prod)

        if "product:" in prod:
            product_value = prod.split("product:")[1].strip()
            info["product"] = product_value
        else:
            info["product"] = prod

        cur_slot = _fastboot(["getvar", "current-slot"], timeout=2, serial=target_serial) or ""
        cur_slot = clean_fastboot_output(cur_slot)

        if "current-slot:" in cur_slot:
            slot_value = cur_slot.split("current-slot:")[1].strip()
            info["current_slot"] = slot_value
        elif "SLOT:" in cur_slot:
            slot_value = cur_slot.split("SLOT:")[1].strip()
            info["current_slot"] = slot_value
        else:
            info["current_slot"] = cur_slot

        status = "unknown"

        unlock_state = _fastboot(["getvar", "unlocked"], timeout=2, serial=target_serial) or ""
        unlock_state = clean_fastboot_output(unlock_state)
        if "yes" in unlock_state.lower():
            status = "unlocked"
        elif "no" in unlock_state.lower():
            status = "locked"

        if status == "unknown":

            boot_state = _fastboot(["getvar", "secure"], timeout=2, serial=target_serial) or ""
            boot_state = clean_fastboot_output(boot_state)
            if "no" in boot_state.lower():
                status = "unlocked"
            elif "yes" in boot_state.lower():
                status = "locked"
        info["bootloader_unlock"] = status

        info.setdefault("battery", "-")
        info.setdefault("storage_data", "-")
        info.setdefault("kernel", "-")
        info.setdefault("android_version", "-")
    info.update(summary)
    try:
        _overall_cache[_key] = dict(info)
        _overall_cache_ts[_key] = time.monotonic()

        if len(_overall_cache) > 16:
            for _old in list(_overall_cache.keys())[:-16]:
                _overall_cache.pop(_old, None)
                _overall_cache_ts.pop(_old, None)
    except Exception:
        pass
    return info
