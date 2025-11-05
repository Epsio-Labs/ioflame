import mmap
import os
import subprocess
import time
from abc import ABC, abstractmethod
from enum import Enum
from pathlib import Path

from .utils import PAGE_SIZE, drop_pagecache, parse_ioflame_json


class SyncMethod(Enum):
    FSYNC = "fsync"
    FDATASYNC = "fdatasync"
    BACKGROUND = "background"


def next_page_multiple(offset):
    return (offset + (PAGE_SIZE - 1)) & ~(PAGE_SIZE - 1)


def page_offset(offset):
    return offset // PAGE_SIZE


def next_power_of_2(x):
    return 1 if x == 0 else 1 << (x - 1).bit_length()


def get_file_readahead_pages(fd):
    stat_info = os.fstat(fd)
    dev = stat_info.st_dev
    major = os.major(dev)
    minor = os.minor(dev)

    bdi_path = f"/sys/class/bdi/{major}:{minor}/read_ahead_kb"
    try:
        with open(bdi_path, "rb") as f:
            return int(f.read().strip()) // 4
    except FileNotFoundError:
        # We get here in case of btrfs, whose readahead is 4MB.
        return (4 * 1024 * 1024) // 4096


def get_sync_readahead(size, max_ra):
    newsize = next_power_of_2(size)

    if newsize <= max_ra // 32:
        newsize = newsize * 4
    elif newsize <= max_ra // 4:
        newsize = newsize * 2
    else:
        newsize = max_ra

    return newsize


def get_next_readahead_size(cur_size, max_ra):
    if cur_size < max_ra // 16:
        return 4 * cur_size
    elif cur_size <= max_ra // 2:
        return 2 * cur_size
    else:
        return max_ra


def get_resident_pages(file_path):
    # sadly the mincore syscall isn't available in python directly, so resort to vmtouch
    result = subprocess.run(
        ["vmtouch", "-v", str(file_path)], capture_output=True, text=True, check=True
    )
    for line in result.stdout.split("\n"):
        if "Resident Pages" in line:
            resident = int(line.split()[2].split("/")[0])
            return resident
    return 0


def set_aggressive_writeback(dirty_bytes):
    subprocess.run(
        [
            "sysctl",
            "-w",
            f"vm.dirty_background_bytes={max(dirty_bytes, 8192)}",
            f"vm.dirty_bytes={max(dirty_bytes, 8192)}",
            "vm.dirty_writeback_centisecs=300",
            "vm.dirty_expire_centisecs=300",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )


def detect_large_folios(mount_point):
    """
    Detect if filesystem has large folio support by reading a page and checking residency.
    """
    test_file = Path(mount_point) / "data1" / "1mb"

    drop_pagecache()
    fd = os.open(str(test_file), os.O_RDONLY)
    try:
        os.read(fd, PAGE_SIZE)
        max_ra = get_file_readahead_pages(fd) << 12
    finally:
        os.close(fd)

    sync_ra = get_sync_readahead(PAGE_SIZE, max_ra)
    expected_pages = sync_ra // PAGE_SIZE

    resident = get_resident_pages(test_file)
    drop_pagecache()
    return resident > expected_pages


class IORecording(ABC):
    @abstractmethod
    def __init__(self):
        self.path = None
        self.read_bytes = 0
        self.written_bytes = 0


class RecordedFile(IORecording):
    def __init__(self, fd, path, readahead=True, direct=False, has_large_folios=False):
        self._fd = fd
        self.path = path
        self.read_bytes = 0
        self.written_bytes = 0
        self.file_size = os.fstat(fd).st_size
        self.inode = os.fstat(fd).st_ino
        self.readahead_enabled = readahead
        self.has_large_folios = has_large_folios
        self.max_readahead = get_file_readahead_pages(fd) << 12
        self.direct = direct
        if not readahead:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)

    def calculate_readahead(self, size):
        read_page_aligned = next_page_multiple(size)
        sync_ra = get_sync_readahead(read_page_aligned, self.max_readahead)

        if self.has_large_folios and read_page_aligned <= PAGE_SIZE:
            async_ra = get_next_readahead_size(sync_ra, self.max_readahead)
            return min(sync_ra + async_ra, next_page_multiple(self.file_size))

        return min(sync_ra, next_page_multiple(self.file_size))

    def _read_direct_chunk(self, size, offset, track=False):
        # On some filesystems, like btrfs, direct i/o will fallback to buffered i/o when reading a small
        # file (inline data). This will cause ioflame to report a read of 4096 bytes. While other filesystems will
        # correctly do a small read. So
        read_page_aligned = next_page_multiple(size)
        buf = mmap.mmap(-1, read_page_aligned, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
        try:
            bytes_read = os.preadv(self._fd, [buf], offset)
            if track:
                self.read_bytes += read_page_aligned
            return bytes(buf[:bytes_read])
        finally:
            buf.close()

    def _read_direct(self, size, offset=0, track=True):
        if size == -1:
            data = b""
            chunksize = PAGE_SIZE if self.file_size <= 1024 * 1024 else 64 * 1024 * 1024
            while offset < self.file_size:
                chunk = self._read_direct_chunk(chunksize, offset, track)
                if not chunk:
                    break
                data += chunk
                offset += len(chunk)
            return data
        return self._read_direct_chunk(size, offset, track)

    def read(self, size=-1, offset=0, manually_tracked_bytes=None):
        if manually_tracked_bytes is not None:
            self.read_bytes += manually_tracked_bytes
        if self.direct:
            return self._read_direct(size, offset, manually_tracked_bytes is None)
        else:
            return self._buffered_read(size, offset, manually_tracked_bytes is None)

    def _buffered_read(self, size=-1, offset=0, track=True):
        read_page_aligned = next_page_multiple(size)
        # We prefer seek + read syscall for offset 0
        if offset > 0:
            if size == -1:
                raise ValueError("Cannot use offset with size=-1")
            data = os.pread(self._fd, size, offset)
            # Don't account for readahead when reading from middle of file.
            actual_read_size = next_page_multiple(size)
        elif size == -1:
            # Read entire file, and speed things up if file is large - our tests with
            # reading the entire 1GB file wouldn't finish otherwise in reasonable time.
            data = b""
            chunksize = PAGE_SIZE if self.file_size <= 1024 * 1024 else 64 * 1024 * 1024
            while True:
                chunk = os.read(self._fd, chunksize)
                if not chunk:
                    break
                data += chunk
            actual_read_size = next_page_multiple(len(data))
        else:
            os.lseek(self._fd, 0, os.SEEK_SET)
            data = os.read(self._fd, size)
            if self.readahead_enabled:
                actual_read_size = self.calculate_readahead(size)
            else:
                actual_read_size = read_page_aligned
        if track:
            self.read_bytes += actual_read_size
        return data

    def readv(self, buffers):
        bytes_read = os.readv(self._fd, buffers)
        read_page_aligned = next_page_multiple(bytes_read)
        if self.readahead_enabled:
            self.read_bytes += self.calculate_readahead(bytes_read)
        else:
            self.read_bytes += read_page_aligned
        return bytes_read

    def _write_direct_chunk(self, data, offset):
        write_page_aligned = next_page_multiple(len(data))
        buf = mmap.mmap(-1, write_page_aligned, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS)
        try:
            buf.write(data)
            buf.write(b"\x00" * (write_page_aligned - len(data)))
            bytes_written = os.pwrite(self._fd, buf, offset)
            self.written_bytes += write_page_aligned
            return bytes_written
        finally:
            buf.close()

    def _write_buffered_chunk(self, data, offset):
        if offset is not None:
            written = os.pwrite(self._fd, data, offset)
        else:
            written = os.write(self._fd, data)
        self.written_bytes += written
        return written

    def write(self, data):
        write_chunk = (
            self._write_direct_chunk if self.direct else self._write_buffered_chunk
        )

        total_written = 0
        data_len = len(data)
        current_offset = 0

        while total_written < data_len:
            chunk_size = min(PAGE_SIZE, data_len - total_written)
            chunk_data = data[total_written : total_written + chunk_size]
            write_chunk(chunk_data, current_offset)
            total_written += chunk_size
            current_offset += chunk_size

        return total_written

    def sync(self, sync_method):
        if sync_method == SyncMethod.FSYNC:
            os.fsync(self._fd)
        elif sync_method == SyncMethod.FDATASYNC:
            os.fdatasync(self._fd)
        elif sync_method == SyncMethod.BACKGROUND:
            self.close()
            time.sleep(5)
        self.written_bytes = next_page_multiple(self.written_bytes)

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None


class RecordedMmap(IORecording):
    def __init__(self, fd, path, readahead=True):
        self._fd = fd
        self.max_readahead = get_file_readahead_pages(fd) << 12
        self.path = path
        self.read_bytes = 0
        self.written_bytes = 0
        self.size = os.fstat(fd).st_size
        self.inode = os.fstat(fd).st_ino
        self.mmap = mmap.mmap(
            fd, self.size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE
        )
        if not readahead:
            self.mmap.madvise(mmap.MADV_RANDOM, 0, self.size)
        self.readahead_enabled = readahead
        self._closed = False

    def read(self, size=-1, offset=0, tracked_bytes=None):
        if size == -1:
            data = self.mmap[offset:]
            read_size = self.size
        else:
            data = self.mmap[offset : offset + size]
            if self.readahead_enabled:
                # Taken from https://elixir.bootlin.com/linux/v6.17.5/source/mm/filemap.c#L3294
                max_readahead_pages = self.max_readahead // PAGE_SIZE
                readahead_window_size = max_readahead_pages // 2
                start_offset = page_offset(offset) - readahead_window_size
                readahead_start_page = max(0, start_offset)
                readahead_end_page = min(
                    page_offset(next_page_multiple(self.size)),
                    readahead_start_page + max_readahead_pages,
                )
                read_size = (readahead_end_page - readahead_start_page) * PAGE_SIZE
            else:
                read_size = size
        if tracked_bytes is not None:
            self.read_bytes += tracked_bytes
        else:
            self.read_bytes += next_page_multiple(read_size)
        return bytes(data)

    def write(self, data, offset=0):
        self.mmap[offset : offset + len(data)] = data
        self.written_bytes += next_page_multiple(len(data))
        return len(data)

    def sync(self, sync_method):
        if sync_method == SyncMethod.FSYNC:
            os.fsync(self._fd)
        elif sync_method == SyncMethod.FDATASYNC:
            os.fdatasync(self._fd)
        elif sync_method == SyncMethod.BACKGROUND:
            self.close()
            time.sleep(5)
        self.written_bytes = next_page_multiple(self.written_bytes)

    def close(self):
        # A hack to prevent an error on test end when we close the same file again,
        # as some tests manually close it
        if not self._closed:
            self.mmap.close()
            os.close(self._fd)
            self._closed = True

    def delete(self):
        os.unlink(self.path)


class IORecorder:
    def __init__(self, base_path):
        self.base_path = Path(base_path)
        self.files = []
        self.manual_operations = []
        self.has_large_folios = detect_large_folios(base_path)

    def track_operation(self, operation):
        self.manual_operations.append(operation)

    def open(self, filename, mode="rb", direct=False, readahead=True):
        assert not (
            direct and readahead and "r" in mode
        ), "Direct doesn't make sense together with readahead"
        full_path = self.base_path / filename

        flags = {
            "r": os.O_RDONLY,
            "w": os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
            "a": os.O_WRONLY | os.O_CREAT | os.O_APPEND,
        }.get(mode[0], None)
        if "+" in mode:
            flags = os.O_RDWR | (flags & ~os.O_RDONLY)

        if direct:
            flags |= os.O_DIRECT

        fd = os.open(str(full_path), flags, 0o664)
        recorded = RecordedFile(
            fd,
            full_path,
            readahead=readahead,
            direct=direct,
            has_large_folios=self.has_large_folios,
        )
        self.files.append(recorded)
        return recorded

    def open_mmap(self, filename, create_size=PAGE_SIZE, readahead=True):
        full_path = self.base_path / filename
        fd = os.open(str(full_path), os.O_RDWR | os.O_CREAT, 0o664)

        file_size = os.fstat(fd).st_size
        if file_size == 0 and create_size > 0:
            os.ftruncate(fd, create_size)

        recorded = RecordedMmap(fd, full_path, readahead=readahead)
        self.files.append(recorded)
        return recorded

    def assert_matches_ioflame(self, json_tree):
        path_stats = {}
        all_operations = self.files + self.manual_operations
        for recorded in all_operations:
            path = recorded.path
            if path not in path_stats:
                path_stats[path] = [0, 0]
            path_stats[path][0] += recorded.read_bytes
            path_stats[path][1] += recorded.written_bytes

        ioflame_stats = parse_ioflame_json(json_tree)

        for path, (expected_read, expected_write) in path_stats.items():
            file_stats = ioflame_stats.get(path)

            assert (
                file_stats is not None
            ), f"{path} not found in ioflame output. Available files: {list(ioflame_stats.keys())}"

            actual_read = file_stats["read_bytes"]
            # read does this on its own, writes have syncing etc. which complicates things a bit
            actual_write = next_page_multiple(file_stats["written_bytes"])

            assert expected_read == actual_read, (
                f"Read mismatch for {path}: tracked {expected_read} bytes "
                f"ioflame shows {actual_read} bytes"
            )

            assert expected_write == actual_write, (
                f"Write mismatch for {path}: tracked {expected_write} bytes "
                f"ioflame shows {actual_write} bytes"
            )

    def cleanup(self):
        for f in self.files:
            f.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.cleanup()
        return False
