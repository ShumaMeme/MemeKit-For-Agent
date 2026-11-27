

from __future__ import annotations

import os
import queue
import shlex
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

APP_TITLE = "MemeKit For Agent · 命令行控制台"

HELP_TEXT = """\
MemeKit For Agent 命令行控制台

直接在下面输入命令（不用写 memekit-agent，例如：doctor）：
  doctor                              环境自检（先跑这个）
  devices                             看设备连上没有
  info --serial 序列号                 机型 / 分区 / 锁状态
  bl status --serial 序列号            Bootloader 锁没锁
  payload list --rom <OTA包>           只看包内分区（秒出，不解包）
  payload verify --rom <OTA包> --serial X   校验机型与版本
  payload extract --rom <OTA包> --partitions init_boot
  root patch --boot init_boot.img --manager magisk --dry-run   预演修补
  root patch --boot init_boot.img --manager magisk --yes       只在电脑/手机上修补，不刷入
  root flash --image patched.img --partition init_boot --yes   单独刷入（会重启到 fastboot）

Agent 调用不受影响：命令行与窗口用的是同一套代码。
"""

QUICK: list[tuple[str, str]] = [
    ("环境自检", "doctor"),
    ("设备列表", "devices"),
    ("Bootloader 状态", "bl status"),
    ("设备信息", "info"),
    ("工作目录", ""),
    ("清空输出", ""),
]

class ConsoleApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.proc: subprocess.Popen[str] | None = None
        self.q: queue.Queue[tuple[str, Any]] = queue.Queue()

        root.title(APP_TITLE)
        root.geometry("980x660")
        root.minsize(760, 480)

        self._build_style()
        self._build_widgets()

        self._append(HELP_TEXT, "help")
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(60, self._drain)

    def _build_style(self) -> None:
        st = ttk.Style()
        try:
            st.theme_use("clam")
        except tk.TclError:
            pass
        self.bg = "#14161a"
        self.fg = "#e6e6e6"
        self.dim = "#8b949e"
        st.configure("TFrame", background=self.bg)
        st.configure("TLabel", background=self.bg, foreground=self.fg)
        st.configure("TButton", padding=(10, 4))
        self.root.configure(bg=self.bg)

    def _build_widgets(self) -> None:
        top = ttk.Frame(self.root, padding=(12, 10, 12, 6))
        top.pack(fill="x")

        ttk.Label(top, text="MemeKit For Agent", font=("Helvetica", 14, "bold")).pack(side="left")
        ttk.Label(top, text="  命令行控制台 · 输出与终端一致", foreground=self.dim).pack(side="left")

        bar = ttk.Frame(self.root, padding=(12, 0, 12, 6))
        bar.pack(fill="x")
        for label, cmd in QUICK:
            ttk.Button(bar, text=label,
                       command=lambda l=label, c=cmd: self._quick(l, c)).pack(side="left", padx=(0, 6))

        body = ttk.Frame(self.root, padding=(12, 0, 12, 6))
        body.pack(fill="both", expand=True)

        self.text = tk.Text(body, wrap="word", bg="#0f1115", fg=self.fg,
                            insertbackground=self.fg, relief="flat",
                            font=("Consolas", 11),
                            padx=10, pady=8)
        sb = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=sb.set, state="disabled")
        self.text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        self.text.tag_configure("help", foreground="#9ecbff")
        self.text.tag_configure("cmd", foreground="#7ee787")
        self.text.tag_configure("err", foreground="#ff7b72")
        self.text.tag_configure("meta", foreground=self.dim)

        bottom = ttk.Frame(self.root, padding=(12, 0, 12, 10))
        bottom.pack(fill="x")

        ttk.Label(bottom, text="命令").pack(side="left")
        self.entry = ttk.Entry(bottom, font=("Consolas", 11))
        self.entry.pack(side="left", fill="x", expand=True, padx=8)
        self.entry.bind("<Return>", lambda _e: self._run_entry())

        self.run_btn = ttk.Button(bottom, text="运行", command=self._run_entry)
        self.run_btn.pack(side="left")
        self.stop_btn = ttk.Button(bottom, text="停止", command=self._stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(6, 0))

        self.status = ttk.Label(self.root, text="就绪", foreground=self.dim, padding=(12, 0, 12, 8))
        self.status.pack(fill="x", side="bottom")

    def _quick(self, label: str, cmd: str) -> None:
        if label == "清空输出":
            self._clear()
            return
        if label == "工作目录":
            self._open_work()
            return
        self.entry.delete(0, "end")
        self.entry.insert(0, cmd)
        self._run(cmd)

    def _run_entry(self) -> None:
        cmd = self.entry.get().strip()
        if cmd:
            self._run(cmd)

    def _argv(self, cmd: str) -> list[str]:

        try:
            parts = shlex.split(cmd, posix=False)
        except ValueError as e:
            raise SystemExit(f"命令解析失败：{e}") from e

        if parts and parts[0] in ("memekit-agent", "memekit", "memekit-agent.exe"):
            parts = parts[1:]

        from .paths import exe_path

        exe = exe_path()
        if exe is not None:
            return [str(exe), *parts]
        return [sys.executable, "-m", "memekit_agent", *parts]

    def _run(self, cmd: str) -> None:
        if self.proc is not None and self.proc.poll() is None:
            messagebox.showinfo(APP_TITLE, "上一条命令还在跑，先等它结束（或点「停止」）。")
            return

        self._append(f"\n$ memekit-agent {cmd}\n", "cmd")
        try:
            argv = self._argv(cmd)
        except SystemExit as e:
            self._append(f"{e}\n", "err")
            return

        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUTF8", "1")

        try:
            self.proc = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=env,
            )
        except Exception as e:
            self._append(f"启动失败：{type(e).__name__}: {e}\n", "err")
            return

        self.status.configure(text="运行中…", foreground="#f2cc60")
        self.run_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()

    def _pump(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            self.q.put(("out", line.rstrip("\n")))
        self.q.put(("done", proc.wait()))

    def _drain(self) -> None:
        try:
            while True:
                kind, value = self.q.get_nowait()
                if kind == "out":
                    self._append(value + "\n")
                elif kind == "done":
                    code = int(value)
                    tag = "cmd" if code == 0 else "err"
                    self._append(f"[退出码 {code}]\n", tag)
                    self.status.configure(
                        text="就绪" if code == 0 else f"上一条命令失败（退出码 {code}）",
                        foreground="#7ee787" if code == 0 else "#ff7b72")
                    self.proc = None
                    self.run_btn.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
        except queue.Empty:
            pass
        self.root.after(60, self._drain)

    def _stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self._append("[已请求终止]\n", "meta")

    def _append(self, text: str, tag: str | None = None) -> None:
        self.text.configure(state="normal")
        self.text.insert("end", text, tag or ())
        self.text.see("end")
        self.text.configure(state="disabled")

    def _clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def _open_work(self) -> None:
        from .paths import work_root

        p = work_root()
        try:
            os.startfile(str(p))
        except Exception as e:
            messagebox.showerror(APP_TITLE, f"打不开 {p}\n{e}")
        else:
            self._append(f"已打开工作目录：{p}\n", "meta")

    def _on_close(self) -> None:
        self._stop()
        self.root.destroy()

def _app_icon() -> Path | None:

    from .paths import install_root, resource_root

    here = Path(__file__).resolve().parent.parent
    for cand in (resource_root() / "memekit.ico",
                 install_root() / "assets" / "memekit.ico",
                 here / "assets" / "memekit.ico"):
        if cand.is_file():
            return cand
    return None

def main(argv: list[str] | None = None) -> int:

    try:
        root = tk.Tk()
    except Exception as e:
        print(f"无法创建窗口：{type(e).__name__}: {e}", file=sys.stderr)
        print("请确认已安装带 Tkinter 的 Python。",
              file=sys.stderr)
        return 2

    icon = _app_icon()
    if icon:
        try:
            root.iconbitmap(default=str(icon))
        except Exception:
            pass

    from . import human
    if human.is_human():
        try:
            import ctypes
            hwnd = int(ctypes.windll.kernel32.GetConsoleWindow())
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass

    app = ConsoleApp(root)
    if argv:
        first = " ".join(argv)
        app.entry.insert(0, first)
        root.after(200, app._run_entry)
    root.mainloop()
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
