

import os
from threading import Lock

_HAS_PREAD = hasattr(os, 'pread')
_HAS_PWRITE = hasattr(os, 'pwrite')

class MTIOBase:
    def read(self, off: int, size: int) -> bytes:
        raise NotImplementedError

    def readinto(self, off: int, size: int, ba) -> int:
        raise NotImplementedError

    def write(self, off: int, content: bytes) -> int:
        raise NotImplementedError

    def get_size(self) -> int:
        raise NotImplementedError

    def set_size(self, size: int):
        raise NotImplementedError

    def close(self):
        raise NotImplementedError

class MTFile(MTIOBase):
    def __init__(self, path: str, mode: str):

        if 'b' not in mode:
            mode = mode + 'b'
        self._f = open(path, mode)
        self._lock = Lock()

    def read(self, off: int, size: int) -> bytes:
        with self._lock:
            self._f.seek(off, os.SEEK_SET)
            return self._f.read(size)

    def readinto(self, off: int, size: int, ba) -> int:
        with self._lock:
            self._f.seek(off, os.SEEK_SET)
            return self._f.readinto(ba)

    def write(self, off: int, content: bytes) -> int:
        with self._lock:
            self._f.seek(off, os.SEEK_SET)
            return self._f.write(content)

    def get_size(self) -> int:
        with self._lock:
            cur = self._f.tell()
            self._f.seek(0, os.SEEK_END)
            sz = self._f.tell()
            self._f.seek(cur, os.SEEK_SET)
            return sz

    def set_size(self, size: int):
        with self._lock:
            self._f.truncate(size)

    def close(self):
        with self._lock:
            try:
                self._f.close()
            except Exception:
                pass

class MTMMapFile(MTIOBase):

    def __init__(self, path: str, mode: str = 'r'):
        import mmap
        if 'b' not in mode:
            mode = mode + 'b'
        self._path = path
        self._f = open(path, mode)
        self._fd = self._f.fileno()
        self._size = os.fstat(self._fd).st_size

        self._mm = None
        if 'r' in mode and self._size > 0:
            try:
                self._mm = mmap.mmap(self._fd, length=0, access=mmap.ACCESS_READ)
            except Exception:
                self._mm = None

        self._lock = None if (_HAS_PREAD and _HAS_PWRITE) else Lock()

    def read(self, off: int, size: int) -> bytes:
        if self._mm is not None:

            return self._mm[off:off + size]
        if _HAS_PREAD:

            return os.pread(self._fd, size, off)

        with self._lock:
            os.lseek(self._fd, off, os.SEEK_SET)
            return os.read(self._fd, size)

    def readinto(self, off: int, size: int, ba) -> int:
        if self._mm is not None:
            data = self._mm[off:off + size]
            n = min(len(data), len(ba))
            ba[:n] = data[:n]
            return n
        if _HAS_PREAD:

            data = os.pread(self._fd, size, off)
            n = min(len(data), len(ba))
            ba[:n] = data[:n]
            return n

        with self._lock:
            os.lseek(self._fd, off, os.SEEK_SET)
            data = os.read(self._fd, size)
            n = min(len(data), len(ba))
            ba[:n] = data[:n]
            return n

    def write(self, off: int, content: bytes) -> int:
        if _HAS_PWRITE:

            return os.pwrite(self._fd, content, off)

        with self._lock:
            os.lseek(self._fd, off, os.SEEK_SET)
            return os.write(self._fd, content)

    def get_size(self) -> int:
        return os.fstat(self._fd).st_size

    def set_size(self, size: int):
        os.ftruncate(self._fd, size)
        self._size = size

    def close(self):
        try:
            if self._mm is not None:
                self._mm.close()
        except Exception:
            pass
        try:
            self._f.close()
        except Exception:
            pass
