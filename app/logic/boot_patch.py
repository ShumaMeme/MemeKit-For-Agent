

import os
import shutil
import subprocess
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

REMOTE_WORK_DIR = "/data/local/tmp/MemeKit_boot_patch_workspace"

MANAGER_TYPE_KERNELSU = "kernelsu"
MANAGER_TYPE_MAGISK = "magisk"
MANAGER_TYPE_APATCH = "apatch"

MANAGER_NAME_TO_TYPE = {
    "KernelSU": MANAGER_TYPE_KERNELSU,
    "Sukisu Ultra": MANAGER_TYPE_KERNELSU,
    "Magisk": MANAGER_TYPE_MAGISK,
    "Magisk Alpha": MANAGER_TYPE_MAGISK,
    "APatch": MANAGER_TYPE_APATCH,
}

def normalize_lib_folder(abi: str) -> str:

    abi = (abi or "").strip()
    if abi.startswith("arm64-v8a"):
        return "arm64-v8a"
    if abi.startswith("armeabi-v7a") or abi.startswith("armeabi"):
        return "armeabi-v7a"
    if abi.startswith("riscv64"):
        return "riscv64"
    if abi.startswith("x86_64"):
        return "x86_64"
    if abi.startswith("x86"):
        return "x86"
    raise ValueError(f"暂不支持该设备 ABI: {abi}")

def shell_quote(value: str) -> str:

    return "'{}'".format(str(value).replace("'", "'\"'\"'"))

class BootPatchLogic:

    def __init__(
        self,
        adb_path: str,
        fastboot_path: str,
        log_callback: Callable[[str], None],
        step_start_callback: Optional[Callable[[str, str], None]] = None,
        step_finish_callback: Optional[Callable[[str, bool, str], None]] = None,
        stop_flag_check: Optional[Callable[[], bool]] = None,
    ):
        self.adb = str(adb_path)
        self.fastboot = str(fastboot_path)
        self.log = log_callback
        self._step_start = step_start_callback or (lambda _sid, _t: None)
        self._step_finish = step_finish_callback or (lambda _sid, _s, _m: None)
        self._stop_check = stop_flag_check or (lambda: False)
        self._current_proc: Optional[subprocess.Popen] = None

    def _is_cancelled(self) -> bool:
        return self._stop_check()

    def _sleep(self, secs: float):

        end = time.time() + secs
        while time.time() < end:
            if self._is_cancelled():
                return
            time.sleep(0.1)

    def _run_adb(
        self,
        serial: str,
        args: List[str],
        timeout: Optional[int] = None,
        *,
        quiet: bool = False,
    ) -> Tuple[int, str]:

        cmd = [self.adb]
        if serial:
            cmd += ["-s", serial]
        cmd += args
        return self._run_cmd(cmd, timeout, quiet=quiet)

    def _run_fastboot(
        self,
        serial: str,
        args: List[str],
        timeout: Optional[int] = None,
        *,
        quiet: bool = False,
    ) -> Tuple[int, str]:

        cmd = [self.fastboot]
        if serial:
            cmd += ["-s", serial]
        cmd += args
        return self._run_cmd(cmd, timeout, quiet=quiet)

    def _run_cmd(
        self,
        cmd: List[str],
        timeout: Optional[int] = None,
        *,
        quiet: bool = False,
    ) -> Tuple[int, str]:
        proc = None
        try:
            startupinfo = None
            creationflags = 0
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                creationflags = subprocess.CREATE_NO_WINDOW

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding='utf-8',
                errors='replace',
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
            self._current_proc = proc

            deadline = (time.monotonic() + float(timeout)) if timeout else None
            _watchdog = None
            if deadline is not None:
                def _tko():
                    try:
                        proc.kill()
                    except Exception:
                        pass
                _watchdog = threading.Timer(
                    max(0.0, deadline - time.monotonic()), _tko)
                _watchdog.daemon = True
                _watchdog.start()

            out_lines: List[str] = []
            while True:
                if self._is_cancelled():

                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    if proc.stdout:
                        try:
                            proc.stdout.close()
                        except Exception:
                            pass
                    try:
                        proc.wait(timeout=2)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    break
                if deadline is not None and time.monotonic() > deadline:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    try:
                        proc.wait(timeout=5)
                    except Exception:
                        pass
                    break
                if proc.stdout is None:
                    break
                line = proc.stdout.readline()
                if not line:

                    if proc.poll() is None:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                        try:
                            proc.wait(timeout=2)
                        except Exception:
                            pass
                    break
                s = line.strip()
                if s and not quiet:
                    self.log(s)
                out_lines.append(s)

            try:
                exit_code = proc.wait(timeout=5) if proc.poll() is None else proc.poll()
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait()
                except Exception:
                    pass
                exit_code = -1
            return exit_code, "\n".join(out_lines)
        except Exception as e:
            if proc is not None:
                try:
                    if proc.poll() is None:
                        proc.kill()
                except Exception:
                    pass
                try:
                    proc.wait(timeout=2)
                except Exception:
                    pass
            return -1, str(e)
        finally:
            if _watchdog is not None:
                _watchdog.cancel()
            self._current_proc = None

    def stop(self):

        try:
            if self._current_proc and self._current_proc.poll() is None:
                self._current_proc.terminate()
                if self._current_proc.stdout:
                    try:
                        self._current_proc.stdout.close()
                    except Exception:
                        pass
        except Exception:
            pass

    def _ensure_adb_server(self):

        self._run_cmd([self.adb, "start-server"], quiet=True)

    def install_manager_apk(self, serial: str, apk_path: str, manager_name: str) -> bool:

        self.log(f"正在安装完整 {manager_name} APK...")
        code, out = self._run_adb(serial, ["install", "-r", "-d", str(apk_path)], quiet=False)
        if code != 0:
            raise RuntimeError(f"APK_INSTALL_FAILED: {manager_name} APK 安装失败: {out}")
        self.log(f"✅ {manager_name} APK 安装完成")
        return True

    def verify_manager_installed(self, serial: str, package_name: str, manager_name: str) -> bool:

        self.log(f"验证 {manager_name} 是否已安装...")
        code, out = self._run_adb(serial, ["shell", f"pm list packages {package_name}"], quiet=True)
        if code != 0 or package_name not in out:
            raise RuntimeError(f"APK_INSTALL_FAILED: {manager_name} 未安装到手机 (包名: {package_name})")
        self.log(f"✅ {manager_name} 已安装确认")
        return True

    def read_device_abi(self, serial: str) -> str:

        self.log("读取设备 ABI 信息...")
        code, out = self._run_adb(serial, ["shell", "getprop", "ro.product.cpu.abi"], quiet=True)
        if code != 0:
            raise RuntimeError(f"读取设备 ABI 失败: {out}")
        abi = ""
        for line in out.splitlines():
            line = line.strip()
            if line:
                abi = line
        if not abi:
            raise RuntimeError("设备 ABI 为空，无法选择对应的修补二进制")
        self.log(f"设备 ABI: {abi}")
        return abi

    def extract_kit_from_apk(
        self,
        apk_path: str,
        output_root: Path,
        device_abi: str,
        manager_type: str,
    ) -> Tuple[Path, List[Path]]:

        apk_path = Path(apk_path)
        if not apk_path.exists() or not apk_path.is_file():
            raise RuntimeError(f"APK 文件不存在: {apk_path}")

        lib_folder = normalize_lib_folder(device_abi)

        optional_libs: List[Tuple[str, str]] = []
        optional_assets: List[Tuple[str, str]] = []

        if manager_type == MANAGER_TYPE_KERNELSU:
            extract_dir_name = "kernelsu-kit"

            required_libs: List[Tuple[str, str]] = []
            required_assets: List[Tuple[str, str]] = []

            optional_libs.append((f"lib/{lib_folder}/libmagiskboot.so", "magiskboot"))
        elif manager_type == MANAGER_TYPE_MAGISK:
            extract_dir_name = "magisk-kit"

            required_assets = [
                ("assets/boot_patch.sh", "boot_patch.sh"),
                ("assets/util_functions.sh", "util_functions.sh"),
            ]
            optional_assets.append(("assets/stub.apk", "stub.apk"))
            required_libs = [
                (f"lib/{lib_folder}/libmagisk.so", "magisk"),
                (f"lib/{lib_folder}/libmagiskboot.so", "magiskboot"),
                (f"lib/{lib_folder}/libmagiskinit.so", "magiskinit"),
                (f"lib/{lib_folder}/libinit-ld.so", "init-ld"),
                (f"lib/{lib_folder}/libbusybox.so", "busybox"),
            ]
        elif manager_type == MANAGER_TYPE_APATCH:
            extract_dir_name = "apatch-kit"

            required_assets = [
                ("assets/boot_patch.sh", "boot_patch.sh"),
                ("assets/util_functions.sh", "util_functions.sh"),
                ("assets/kpimg", "kpimg"),
            ]
            required_libs = [
                (f"lib/{lib_folder}/libkptools.so", "kptools"),
                (f"lib/{lib_folder}/libbusybox.so", "busybox"),
            ]

            optional_libs = [
                (f"lib/{lib_folder}/libmagiskboot.so", "magiskboot"),
            ]
        else:
            raise RuntimeError(f"不支持的管理器类型: {manager_type}")

        extract_dir = output_root / extract_dir_name
        if extract_dir.exists():
            shutil.rmtree(extract_dir, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)

        self.log(f"正在从 APK 提取修补工具（{manager_type}）...")
        with zipfile.ZipFile(str(apk_path), 'r') as zf:

            if manager_type == MANAGER_TYPE_KERNELSU:
                required_libs = [(self._find_ksud_entry(zf, lib_folder), "ksud")]

            for entry_name, file_name in required_assets:
                try:
                    zf.getinfo(entry_name)
                except KeyError:
                    raise RuntimeError(f"APK 缺少资源文件: {entry_name}")
                self._extract_zip_entry(zf, entry_name, extract_dir / file_name)

            for entry_name, file_name in optional_assets:
                try:
                    zf.getinfo(entry_name)
                    self._extract_zip_entry(zf, entry_name, extract_dir / file_name)
                    self.log(f"可选资源已提取: {file_name}")
                except KeyError:
                    self.log(f"可选资源不存在，跳过: {entry_name}")

            for entry_name, file_name in required_libs:
                try:
                    zf.getinfo(entry_name)
                except KeyError:
                    raise RuntimeError(f"APK 缺少 ABI 对应二进制: {entry_name}")
                self._extract_zip_entry(zf, entry_name, extract_dir / file_name)

            for entry_name, file_name in optional_libs:
                try:
                    zf.getinfo(entry_name)
                    self._extract_zip_entry(zf, entry_name, extract_dir / file_name)
                    self.log(f"可选文件已提取: {file_name}")
                except KeyError:
                    self.log(f"可选文件不存在，跳过: {entry_name}")

            if manager_type == MANAGER_TYPE_MAGISK:
                chromeos_entries = [
                    ("assets/chromeos/futility", "chromeos/futility"),
                    ("assets/chromeos/kernel.keyblock", "chromeos/kernel.keyblock"),
                    ("assets/chromeos/kernel_data_key.vbprivk", "chromeos/kernel_data_key.vbprivk"),
                ]
                all_exist = True
                for entry_name, _ in chromeos_entries:
                    try:
                        zf.getinfo(entry_name)
                    except KeyError:
                        all_exist = False
                        break
                if all_exist:
                    chromeos_dir = extract_dir / "chromeos"
                    chromeos_dir.mkdir(exist_ok=True)
                    for entry_name, file_name in chromeos_entries:
                        self._extract_zip_entry(zf, entry_name, chromeos_dir / Path(file_name).name)

        relative_files: List[Path] = []
        self._collect_relative_files(extract_dir, extract_dir, relative_files)
        self.log(f"提取完成: {len(relative_files)} 个文件 → {extract_dir}")
        return extract_dir, relative_files

    def _find_ksud_entry(self, zf: zipfile.ZipFile, lib_folder: str) -> str:

        standard = f"lib/{lib_folder}/libksud.so"
        names = set(zf.namelist())
        if standard in names:
            return standard

        prefix = f"lib/{lib_folder}/"
        candidates: List[Tuple[int, str]] = []
        for name in names:
            if not (name.startswith(prefix) and name.endswith(".so")):
                continue
            try:
                info = zf.getinfo(name)
            except KeyError:
                continue

            if info.file_size < 1024 * 1024:
                continue
            candidates.append((int(info.file_size), name))

        candidates.sort(reverse=True)
        if not candidates:
            raise RuntimeError(
                f"APK 中未找到 ksud（ABI: {lib_folder}）。"
                f"该版本可能不含 {lib_folder} 架构，或打包方式不受支持。")

        self.log(f"未找到标准命名的 libksud.so，开始按内容识别（{len(candidates)} 个候选）")
        for size, name in candidates:
            try:
                with zf.open(name) as fp:
                    blob = fp.read(8 * 1024 * 1024)
            except Exception:
                continue
            if b"boot-patch" in blob or b"boot_patch" in blob:
                self.log(f"识别到 ksud: {name}（{size / 1024 / 1024:.1f} MB，"
                         f"含 boot-patch 特征）")
                return name

        raise RuntimeError(
            "APK 中未找到可用的 ksud（标准名与内容特征均未命中）。"
            "请确认使用的是完整的 KernelSU / SukiSU Ultra 发行版。")

    def _extract_zip_entry(self, zf: zipfile.ZipFile, entry_name: str, dest_path: Path):

        dest_parent = dest_path.parent
        if not dest_parent.exists():
            dest_parent.mkdir(parents=True, exist_ok=True)
        with zf.open(entry_name) as src, open(str(dest_path), 'wb') as dst:
            shutil.copyfileobj(src, dst)

    def _collect_relative_files(self, base: Path, current: Path, files: List[Path]):

        for entry in current.iterdir():
            if entry.is_dir():
                self._collect_relative_files(base, entry, files)
            elif entry.is_file():
                files.append(entry.relative_to(base))

    def recreate_remote_dir(self, serial: str, remote_dir: str):

        code, out = self._run_adb(serial, ["shell", f"rm -rf '{remote_dir}' && mkdir -p '{remote_dir}'"], quiet=True)
        if code != 0:
            raise RuntimeError(f"创建手机临时目录失败: {out}")

    def push_files_to_remote(self, serial: str, local_dir: Path, relative_files: List[Path], remote_dir: str):

        for rel in relative_files:
            if self._is_cancelled():
                raise RuntimeError("用户已取消")
            local_path = local_dir / rel

            remote_rel = "/".join(rel.parts)
            remote_path = f"{remote_dir}/{remote_rel}"

            if len(rel.parts) > 1:
                remote_subdir = f"{remote_dir}/" + "/".join(rel.parts[:-1])
                self._run_adb(serial, ["shell", "mkdir", "-p", remote_subdir], quiet=True)
            code, out = self._run_adb(serial, ["push", str(local_path), remote_path], quiet=True)
            if code != 0:
                raise RuntimeError(f"推送修补文件失败: {rel}: {out}")
        self.log("修补资源推送完成")

    def push_boot_to_remote(self, serial: str, boot_path: str, remote_dir: str):

        remote_boot = f"{remote_dir}/boot.img"
        code, out = self._run_adb(serial, ["push", str(boot_path), remote_boot], quiet=True)
        if code != 0:
            raise RuntimeError(f"推送 Boot 文件失败: {out}")
        self.log("Boot 文件推送完成")

    def set_remote_permissions(self, serial: str, remote_dir: str):

        cmd_str = f"dir={shell_quote(remote_dir)}; chmod 755 -R \"$dir\""
        code, out = self._run_adb(serial, ["shell", cmd_str], quiet=True)
        if code != 0:
            raise RuntimeError(f"设置手机端文件权限失败: {out}")
        self.log("手机端文件权限设置完成")

    def verify_remote_tmp(self, serial: str, remote_dir: str, manager_type: str):

        code, out = self._run_adb(serial, ["shell",
            f"echo MemeKit_boot_patch > '{remote_dir}/.rw_test' && [ -f '{remote_dir}/.rw_test' ] && echo TMP_WRITE_OK || (echo TMP_WRITE_FAILED && exit 1)"],
            quiet=True)
        if code != 0:
            raise RuntimeError(f"检测 /data/local/tmp 可写性失败: {out}")

        if manager_type == MANAGER_TYPE_KERNELSU:

            check_cmd = f"cd '{remote_dir}' && [ -s ./ksud ] && ls -l ./ksud && echo TMP_BIN_OK || (echo TMP_BIN_MISSING && exit 1)"
        elif manager_type == MANAGER_TYPE_MAGISK:
            check_cmd = (f"cd '{remote_dir}' && [ -s ./busybox ] && [ -s ./magiskboot ] && "
                         f"[ -s ./magiskinit ] && [ -s ./magisk ] && ls -l ./busybox ./magiskboot ./magiskinit ./magisk && "
                         f"echo TMP_BIN_OK || (echo TMP_BIN_MISSING && exit 1)")
        else:

            check_cmd = (f"cd '{remote_dir}' && [ -s ./boot_patch.sh ] && [ -s ./util_functions.sh ] && "
                         f"[ -s ./kpimg ] && [ -s ./kptools ] && [ -s ./busybox ] && "
                         f"ls -l ./boot_patch.sh ./util_functions.sh ./kpimg ./kptools ./busybox && "
                         f"echo TMP_BIN_OK || (echo TMP_BIN_MISSING && exit 1)")
        code, out = self._run_adb(serial, ["shell", check_cmd], quiet=True)
        if code != 0:
            raise RuntimeError(f"手机端修补文件不完整或不可执行: {out}")

        if manager_type == MANAGER_TYPE_KERNELSU:
            code, out = self._run_adb(serial, ["shell",
                f"cd '{remote_dir}' && ./ksud -V >/dev/null 2>&1 && echo KSUD_EXEC_OK || (echo KSUD_EXEC_FAILED && exit 1)"],
                quiet=True)
            if code != 0:
                raise RuntimeError(f"ksud 无法在手机端执行，请检查 ABI 匹配: {out}")
        elif manager_type == MANAGER_TYPE_MAGISK:
            code, out = self._run_adb(serial, ["shell",
                f"cd '{remote_dir}' && ./magiskboot cleanup >/dev/null 2>&1 && echo MAGISKBOOT_EXEC_OK || (echo MAGISKBOOT_EXEC_FAILED && exit 1)"],
                quiet=True)
            if code != 0:
                raise RuntimeError(f"magiskboot 无法在手机端执行: {out}")
        elif manager_type == MANAGER_TYPE_APATCH:

            code, out = self._run_adb(serial, ["shell",
                f"cd '{remote_dir}' && ./busybox sh -c 'exit 0' >/dev/null 2>&1 && echo BUSYBOX_EXEC_OK || (echo BUSYBOX_EXEC_FAILED && exit 1)"],
                quiet=True)
            if code != 0:
                raise RuntimeError(f"busybox 无法在手机端执行: {out}")
        self.log("手机端环境验证通过")

    def verify_remote_boot_input(self, serial: str, remote_dir: str, manager_type: str):

        if manager_type == MANAGER_TYPE_KERNELSU:
            check_cmd = f"cd '{remote_dir}' && [ -s ./boot.img ] && [ -s ./ksud ] && echo PATCH_INPUTS_OK || (echo PATCH_INPUTS_MISSING && ls -la && exit 1)"
        elif manager_type == MANAGER_TYPE_MAGISK:

            check_cmd = (f"cd '{remote_dir}' && [ -s ./boot.img ] && [ -s ./boot_patch.sh ] && "
                         f"[ -s ./util_functions.sh ] && [ -s ./magiskboot ] && [ -s ./magiskinit ] && "
                         f"[ -s ./magisk ] && [ -s ./init-ld ] && "
                         f"echo PATCH_INPUTS_OK || (echo PATCH_INPUTS_MISSING && ls -la && exit 1)")
        else:
            check_cmd = (f"cd '{remote_dir}' && [ -s ./boot.img ] && [ -s ./boot_patch.sh ] && "
                         f"[ -s ./util_functions.sh ] && [ -s ./kpimg ] && [ -s ./kptools ] && "
                         f"[ -s ./busybox ] && "
                         f"echo PATCH_INPUTS_OK || (echo PATCH_INPUTS_MISSING && ls -la && exit 1)")
        code, out = self._run_adb(serial, ["shell", check_cmd], quiet=True)
        if code != 0:
            raise RuntimeError(f"手机端 patch 输入文件不完整: {out}")

    def execute_patch(
        self,
        serial: str,
        remote_dir: str,
        manager_type: str,
        partition: str = "boot",
    ) -> str:

        if manager_type == MANAGER_TYPE_KERNELSU:

            output_name = f"kernelsu_patched_{partition}_{int(time.time())}.img"

            code, mb_out = self._run_adb(serial, ["shell",
                f"[ -f '{remote_dir}/magiskboot' ] && echo MB_FOUND || echo MB_NOT_FOUND"],
                quiet=True)

            magiskboot_arg = ""
            if "MB_FOUND" in mb_out:
                magiskboot_arg = "--magiskboot ./magiskboot "
                self.log("检测到 magiskboot，将通过 --magiskboot 指定外部文件")
            else:
                self.log("未检测到外部 magiskboot，将使用 ksud 内嵌版本")

            patch_cmd = (
                f"cd '{remote_dir}' && ./ksud boot-patch "
                f"-b ./boot.img -o . --out-name {shell_quote(output_name)} "
                f"{magiskboot_arg}"
                f"--partition {shell_quote(partition)} 2>&1"
            )
            remote_output_path = f"{remote_dir}/{output_name}"
        elif manager_type == MANAGER_TYPE_MAGISK:

            patch_cmd = (
                f"cd '{remote_dir}' && "
                f"export KEEPVERITY=false && "
                f"export KEEPFORCEENCRYPT=false && "
                f"export PATCHVBMETAFLAG=false && "
                f"export RECOVERYMODE=false && "
                f"export LEGACYSAR=false && "
                f"sh ./boot_patch.sh ./boot.img 2>&1"
            )
            remote_output_path = f"{remote_dir}/new-boot.img"
        else:

            patch_cmd = (
                f"cd '{remote_dir}' && "
                f"export ASH_STANDALONE=1 && "
                f"./busybox sh ./boot_patch.sh su ./boot.img 2>&1"
            )
            remote_output_path = f"{remote_dir}/new-boot.img"

        self.log(f"开始执行手机端修补命令（{manager_type}）...")

        code, out = self._run_adb(serial, ["shell", patch_cmd], quiet=False)
        if code != 0:
            raise RuntimeError(f"修补命令执行失败: {out}")

        self.log("验证修补输出文件...")
        verify_cmd = f"[ -s '{remote_output_path}' ] && ls -l '{remote_output_path}' && echo PATCH_OUTPUT_OK || (echo PATCH_OUTPUT_INVALID && exit 1)"
        code, out = self._run_adb(serial, ["shell", verify_cmd], quiet=True)
        if code != 0:
            raise RuntimeError(f"修补输出文件未生成或大小为 0: {out}")
        self.log(f"修补输出文件验证通过: {remote_output_path}")
        return remote_output_path

    def pull_patched_image(self, serial: str, remote_path: str, local_path: Path):

        code, out = self._run_adb(serial, ["pull", remote_path, str(local_path)], quiet=True)
        if code != 0 or not local_path.exists():
            raise RuntimeError(f"拉回修补镜像失败: {out}")
        self.log(f"修补镜像拉回完成: {local_path}")

    def cleanup_remote_dir(self, serial: str, remote_dir: str):

        try:
            self._run_adb(serial, ["shell", f"rm -rf '{remote_dir}'"], quiet=True)
        except Exception:
            pass

    def patch_and_flash(
        self,
        boot_img: str,
        apk_path: str,
        manager_name: str,
        flash_partition: str,
        serial: str,
        work_dir: Path,
        package_name: str = "",
        flash_mode: str = "Bootloader",
    ) -> Path:

        manager_type = MANAGER_NAME_TO_TYPE.get(manager_name, MANAGER_TYPE_MAGISK)
        boot_path = Path(boot_img)
        if not boot_path.exists() or not boot_path.is_file():
            raise RuntimeError("boot.img 路径无效")

        sid_dev = str(uuid.uuid4())
        self._step_start(sid_dev, "检测设备状态")
        from app.services import adb_service
        mode, detected_serial = adb_service.detect_connection_mode()
        if serial:
            detected_serial = serial
            mode = "system"
        if mode != "system" or not detected_serial:
            self._step_finish(sid_dev, False, "设备不在系统模式")
            raise RuntimeError("请确保手机在系统模式并连接 ADB")
        self.log(f"设备已连接: {detected_serial} (模式: {mode})")
        self._step_finish(sid_dev, True, mode)

        self._ensure_adb_server()

        sid_install = str(uuid.uuid4())
        self._step_start(sid_install, f"安装 {manager_name} APK")
        try:
            self.install_manager_apk(detected_serial, apk_path, manager_name)

            if package_name:
                self.verify_manager_installed(detected_serial, package_name, manager_name)
            self._step_finish(sid_install, True, "")
        except RuntimeError as e:
            self._step_finish(sid_install, False, str(e))
            raise

        sid_abi = str(uuid.uuid4())
        self._step_start(sid_abi, "读取设备 ABI")
        try:
            device_abi = self.read_device_abi(detected_serial)
            self._step_finish(sid_abi, True, device_abi)
        except Exception as e:
            self._step_finish(sid_abi, False, str(e))
            raise

        sid_extract = str(uuid.uuid4())
        self._step_start(sid_extract, f"提取修补工具 ({manager_name})")
        local_extract_root = work_dir / "boot_patch_temp"
        try:
            extract_dir, relative_files = self.extract_kit_from_apk(
                apk_path, local_extract_root, device_abi, manager_type
            )
            self._step_finish(sid_extract, True, f"{len(relative_files)} 个文件")
        except Exception as e:
            self._step_finish(sid_extract, False, str(e))
            raise

        try:

            sid_push = str(uuid.uuid4())
            self._step_start(sid_push, "推送修补资源到手机")
            try:
                self.recreate_remote_dir(detected_serial, REMOTE_WORK_DIR)
                self.push_files_to_remote(detected_serial, extract_dir, relative_files, REMOTE_WORK_DIR)
                self.push_boot_to_remote(detected_serial, str(boot_path), REMOTE_WORK_DIR)
                self._step_finish(sid_push, True, "")
            except Exception as e:
                self._step_finish(sid_push, False, str(e))
                raise

            sid_perm = str(uuid.uuid4())
            self._step_start(sid_perm, "设置权限并验证环境")
            try:
                self.set_remote_permissions(detected_serial, REMOTE_WORK_DIR)
                self.verify_remote_tmp(detected_serial, REMOTE_WORK_DIR, manager_type)
                self.verify_remote_boot_input(detected_serial, REMOTE_WORK_DIR, manager_type)
                self._step_finish(sid_perm, True, "")
            except Exception as e:
                self._step_finish(sid_perm, False, str(e))
                raise

            sid_patch = str(uuid.uuid4())
            self._step_start(sid_patch, "执行自动修补")
            try:
                remote_output = self.execute_patch(
                    detected_serial, REMOTE_WORK_DIR, manager_type,
                    partition=flash_partition,
                )
                self._step_finish(sid_patch, True, "")
            except Exception as e:
                self._step_finish(sid_patch, False, str(e))
                raise

            sid_pull = str(uuid.uuid4())
            self._step_start(sid_pull, "拉回修补镜像")
            patched_local = work_dir / f"patched_{flash_partition}_{int(time.time())}.img"
            try:
                self.pull_patched_image(detected_serial, remote_output, patched_local)
                self._step_finish(sid_pull, True, str(patched_local.name))
            except Exception as e:
                self._step_finish(sid_pull, False, str(e))
                raise

            self.cleanup_remote_dir(detected_serial, REMOTE_WORK_DIR)

            reboot_target = "fastboot" if flash_mode == "Fastbootd" else "bootloader"
            sid_flash = str(uuid.uuid4())
            self._step_start(sid_flash, f"刷入修补镜像 ({flash_partition})")
            try:
                self.log(f"重启至 {reboot_target}...")
                self._run_adb(detected_serial, ["reboot", reboot_target], quiet=True)
                self._sleep(7)
                self.log("正在刷写修补镜像...")
                code, out = self._run_fastboot(
                    detected_serial,
                    ["flash", flash_partition, str(patched_local)],
                    quiet=False,
                )
                if code != 0:
                    raise RuntimeError(f"刷写失败: {out}")
                self._step_finish(sid_flash, True, "")
            except Exception as e:
                self._step_finish(sid_flash, False, str(e))
                raise

            sid_reboot = str(uuid.uuid4())
            self._step_start(sid_reboot, "重启系统")
            try:
                self._run_fastboot(detected_serial, ["reboot"], quiet=True)
                self._step_finish(sid_reboot, True, "")
            except Exception as e:
                self._step_finish(sid_reboot, False, str(e))
                raise

            self.log("恭喜你，成功获取到了Root权限")
            return patched_local

        finally:

            self.cleanup_remote_dir(detected_serial, REMOTE_WORK_DIR)

            try:
                if work_dir.exists():
                    shutil.rmtree(work_dir, ignore_errors=True)
            except Exception:
                pass
