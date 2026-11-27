

import bz2
import hashlib
import lzma
import os
import struct
import time
import uuid
from concurrent import futures
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from multiprocessing import cpu_count
from threading import Event
from typing import Callable, Optional

from zstd import ZSTD_uncompress

from . import mtio
from .future_util import wait_interruptible
from .update_metadata_pb2 import InstallOperation
from . import update_metadata_pb2 as um
from .ziputil import get_zip_stored_entry_offset

def u32(x: bytes) -> int:
    return struct.unpack('>I', x)[0]

def u64(x: bytes) -> int:
    return struct.unpack('>Q', x)[0]

@dataclass
class _Op:
    operation: InstallOperation
    offset: int
    length: int

class DumperCore:
    def __init__(
        self,
        *,
        payload_file: mtio.MTIOBase,
        out_dir: str,
        partitions: str = '',
        workers: int = cpu_count(),
        log_callback: Optional[Callable[[str], None]] = None,
        step_start: Optional[Callable[[str, str], None]] = None,
        step_finish: Optional[Callable[[str, bool, str], None]] = None,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        byte_progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_event: Optional[Event] = None,
    ):
        self.payloadfile = payload_file
        self.out = out_dir
        self.images = partitions
        self.workers = workers
        self.log = log_callback or (lambda _m: None)
        self.step_start = step_start or (lambda _i, _t: None)
        self.step_finish = step_finish or (lambda _i, _s, _m: None)
        self.progress_callback = progress_callback or (lambda _c, _t: None)
        self.byte_progress_callback = byte_progress_callback or (lambda _c, _t: None)
        self.cancel = cancel_event or Event()

        try:
            off, size = get_zip_stored_entry_offset(self.payloadfile, 'payload.bin')
            self.base_off = int(off)
            self.payload_size = int(size)
        except Exception:
            self.base_off = 0
            self.payload_size = int(self.payloadfile.get_size())

        self.parse_metadata()

    def _read_payload(self, rel_off: int, size: int) -> bytes:
        if rel_off < 0 or size < 0:
            raise ValueError('invalid read range')
        end = rel_off + size
        if end > self.payload_size:
            raise ValueError(f'read out of Payload.bin boundary: {rel_off=} {size=} payload_size={self.payload_size}')
        return self.payloadfile.read(self.base_off + rel_off, size)

    def _check_cancel(self):
        if self.cancel.is_set():
            raise RuntimeError('cancelled')

    def parse_metadata(self):
        sid = str(uuid.uuid4())
        self.step_start(sid, "解析 Payload 元数据")
        try:
            head_len = 4 + 8 + 8 + 4
            fp = 0
            buffer = self._read_payload(fp, head_len)
            fp += head_len
            if len(buffer) != head_len:
                raise RuntimeError('payload header too short')
            magic = buffer[:4]
            if magic != b'CrAU':
                raise RuntimeError('invalid payload magic')

            file_format_version = u64(buffer[4:12])
            if file_format_version != 2:
                raise RuntimeError(f'unsupported payload version: {file_format_version}')

            manifest_size = u64(buffer[12:20])
            metadata_signature_size = u32(buffer[20:24])

            manifest = self._read_payload(fp, manifest_size)
            fp += manifest_size
            fp += metadata_signature_size
            self.data_offset = fp

            self.dam = um.DeltaArchiveManifest()
            self.dam.ParseFromString(manifest)
            self.block_size = self.dam.block_size
            self.step_finish(sid, True, f"BlockSize={self.block_size}")
        except Exception as e:
            self.step_finish(sid, False, str(e))
            raise e

    @staticmethod
    def _partition_size(ops: list[_Op], block_size: int) -> int:

        end_block = 0
        for op in ops:
            for ext in op.operation.dst_extents:
                end_block = max(end_block, ext.start_block + ext.num_blocks)
        return end_block * block_size

    @staticmethod
    def _op_uncompressed_size(op: _Op, block_size: int) -> int:
        size = 0
        for ext in op.operation.dst_extents:
            size += ext.num_blocks * block_size
        return size

    def _collect_parts(self) -> list:
        if self.images == '':
            partitions = list(self.dam.partitions)
        else:
            targets = [p.strip() for p in self.images.split(',') if p.strip()]
            partitions = [p for p in self.dam.partitions if p.partition_name in targets]

        if len(partitions) == 0:
            self.log('Not operating on any partitions')
            return []

        parts = []
        for partition in partitions:
            ops = []
            for operation in partition.operations:
                ops.append(
                    _Op(
                        operation=operation,
                        offset=self.data_offset + operation.data_offset,
                        length=operation.data_length,
                    )
                )
            parts.append((partition.partition_name, ops))

        parts.sort(
            key=lambda p: (self._partition_size(p[1], self.block_size), p[0])
        )
        return parts

    def run(self):
        parts = self._collect_parts()
        if not parts:
            return
        total_parts = len(parts)

        total_bytes = 0
        for _name, ops in parts:
            for op in ops:
                if op.operation.type != InstallOperation.DISCARD:
                    total_bytes += self._op_uncompressed_size(op, self.block_size)

        done_bytes = 0
        _last_emit = 0.0

        executor = None
        try:
            executor = ThreadPoolExecutor(max_workers=self.workers)
        except Exception as e:
            self.log(f'[PERF] 线程池不可用，回退串行模式: {e}')
            executor = None

        try:
            for idx, (name, ops) in enumerate(parts, 1):
                self._check_cancel()
                n = self._extract_partition(name, ops, executor)
                done_bytes += n or 0

                try:
                    self.progress_callback(idx, total_parts)
                except Exception:
                    pass

                _now = time.perf_counter()
                if _now - _last_emit >= 0.2:
                    _last_emit = _now
                    try:
                        self.byte_progress_callback(done_bytes, total_bytes)
                    except Exception:
                        pass
        finally:
            if executor is not None:
                try:
                    executor.shutdown(wait=True)
                except Exception:
                    pass

    def _extract_partition(
        self, name: str, ops: list[_Op], executor: ThreadPoolExecutor = None
    ) -> int:

        import uuid
        sid = str(uuid.uuid4())
        self.step_start(sid, f"提取 {name}")
        out_path = os.path.join(self.out, f'{name}.img')
        try:
            out_file = mtio.MTMMapFile(out_path, 'w')
        except Exception:
            out_file = mtio.MTFile(out_path, 'w')
        try:
            if executor is not None:
                tasks = [executor.submit(self._do_op, op, out_file) for op in ops]
                dones, undones = wait_interruptible(
                    tasks, return_when=futures.FIRST_EXCEPTION
                )
                for t in dones:
                    e = t.exception(0)
                    if e is not None:
                        raise e
                for t in undones:
                    try:
                        t.cancel()
                    except Exception:
                        pass
            else:
                for op in ops:
                    self._check_cancel()
                    self._do_op(op, out_file)

            total = 0
            for op in ops:
                if op.operation.type != InstallOperation.DISCARD:
                    total += self._op_uncompressed_size(op, self.block_size)

            size = self._partition_size(ops, self.block_size)
            if size > 0:
                out_file.set_size(size)
            self.step_finish(sid, True, "")
        except Exception as e:
            self.step_finish(sid, False, str(e))
            raise e
        finally:
            try:
                out_file.close()
            except Exception:
                pass
        return total

    def _write_dst_extents(self, out_file: mtio.MTIOBase, dst_extents, data: bytes):

        offset = 0
        for ext in dst_extents:
            if self.cancel.is_set():
                raise RuntimeError('cancelled')
            size = ext.num_blocks * self.block_size
            out_file.write(ext.start_block * self.block_size, data[offset:offset + size])
            offset += size

    def _do_op(self, op: _Op, out_file: mtio.MTIOBase):
        if self.cancel.is_set():
            raise RuntimeError('cancelled')

        data = self._read_payload(op.offset, op.length)
        inst = op.operation

        if inst.data_sha256_hash:
            if hashlib.sha256(data).digest() != inst.data_sha256_hash:
                raise RuntimeError('operation data hash mismatch')

        t = inst.type
        if t == InstallOperation.REPLACE_XZ:
            dec = lzma.LZMADecompressor()
            data = dec.decompress(data)
            self._write_dst_extents(out_file, inst.dst_extents, data)
            return
        if t == InstallOperation.REPLACE_BZ:
            dec = bz2.BZ2Decompressor()
            data = dec.decompress(data)
            self._write_dst_extents(out_file, inst.dst_extents, data)
            return
        if t == InstallOperation.REPLACE:
            self._write_dst_extents(out_file, inst.dst_extents, data)
            return

        if hasattr(InstallOperation, 'ZSTD') and t == InstallOperation.ZSTD:
            data = ZSTD_uncompress(data)
            self._write_dst_extents(out_file, inst.dst_extents, data)
            return

        if hasattr(InstallOperation, 'ZERO') and t == InstallOperation.ZERO:
            for ext in inst.dst_extents:
                if self.cancel.is_set():
                    raise RuntimeError('cancelled')
                out_file.write(
                    ext.start_block * self.block_size,
                    b"\x00" * (ext.num_blocks * self.block_size),
                )
            return

        if hasattr(InstallOperation, 'DISCARD') and t == InstallOperation.DISCARD:
            return

        if hasattr(InstallOperation, 'SOURCE_COPY') and t == InstallOperation.SOURCE_COPY:
            raise RuntimeError('differential OTA not supported (SOURCE_COPY)')
        if hasattr(InstallOperation, 'SOURCE_BSDIFF') and t == InstallOperation.SOURCE_BSDIFF:
            raise RuntimeError('differential OTA not supported (SOURCE_BSDIFF)')
        if hasattr(InstallOperation, 'BROTLI_BSDIFF') and t == InstallOperation.BROTLI_BSDIFF:
            raise RuntimeError('differential OTA not supported (BROTLI_BSDIFF)')

        raise RuntimeError(f'unsupported operation type: {t} for partition write')