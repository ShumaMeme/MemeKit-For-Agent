

import os
import time
from multiprocessing import cpu_count
from threading import Event
from typing import Callable, Optional

from .dumper_core import DumperCore
from . import mtio

def _get_physical_cpu_count() -> int:
    logical = cpu_count() or 2
    return max(1, logical // 2)

def extract(
    source_path: str,
    out_dir: str,
    partitions: str = "",
    *,
    workers: Optional[int] = None,
    log_callback: Optional[Callable[[str], None]] = None,
    step_start: Optional[Callable[[str, str], None]] = None,
    step_finish: Optional[Callable[[str, bool, str], None]] = None,
    progress_callback: Optional[Callable[[int, int], None]] = None,
    byte_progress_callback: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[Event] = None,
) -> bool:

    if log_callback is None:
        def log_callback(_msg: str):
            return

    if cancel_event is None:
        cancel_event = Event()

    if workers is None:
        workers = max(1, _get_physical_cpu_count())

    os.makedirs(out_dir, exist_ok=True)

    _t_start = time.perf_counter()
    _src_size = os.path.getsize(source_path) if os.path.exists(source_path) else 0
    log_callback(f"[PERF] Payload 开始: {os.path.basename(source_path)} (workers={workers}, size={_src_size/1048576:.1f}MB)")

    payload_file = None
    try:

        try:
            payload_file = mtio.MTMMapFile(source_path, 'r')
        except Exception:

            payload_file = mtio.MTFile(source_path, 'r')

        dumper = DumperCore(
            payload_file=payload_file,
            out_dir=out_dir,
            partitions=partitions,
            workers=workers,
            log_callback=log_callback,
            step_start=step_start,
            step_finish=step_finish,
            progress_callback=progress_callback,
            byte_progress_callback=byte_progress_callback,
            cancel_event=cancel_event,
        )
        dumper.run()
        _elapsed_ms = (time.perf_counter() - _t_start) * 1000
        _throughput = (_src_size / 1048576) / (_elapsed_ms / 1000) if _elapsed_ms > 0 and _src_size > 0 else 0
        log_callback(f"[PERF] Payload 总耗时: {_elapsed_ms:.1f}ms | 吞吐量: {_throughput:.1f}MB/s | 文件大小: {_src_size/1048576:.1f}MB")
        return not cancel_event.is_set()
    finally:
        try:
            if payload_file is not None:
                payload_file.close()
        except Exception:
            pass
