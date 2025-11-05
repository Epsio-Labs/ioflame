import pytest

from .io_helpers import PAGE_SIZE, SyncMethod, set_aggressive_writeback
from .utils import drop_pagecache, stop_and_compare


@pytest.mark.parametrize("filename", ["1b", "1kb", "1gb"])
def test_mmap_entire_file(io_recorder, ioflame_process, filename):
    m = io_recorder.open_mmap(f"data1/{filename}")
    m.read()
    stop_and_compare(io_recorder, ioflame_process)


def test_mmap_multiple_entire_files(io_recorder, ioflame_process):
    files = ["1b", "1kb", "1mb", "1gb"]
    for filename in files:
        f1 = io_recorder.open_mmap(f"data1/{filename}")
        f1.read()
        f2 = io_recorder.open_mmap(f"data2/{filename}")
        f2.read()
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("filename", ["1b", "1kb", "1mb", "1gb"])
@pytest.mark.parametrize("readahead", [False, True])
def test_mmap_first_page(io_recorder, ioflame_process, filename, readahead):
    m = io_recorder.open_mmap(f"data1/{filename}", readahead=readahead)
    m.read(PAGE_SIZE)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize(
    "filename,offsets",
    [
        ("1mb", [0, 512 * 1024, 1024 * 1024 - PAGE_SIZE]),
        (
            "1gb",
            [0, 256 * 1024 * 1024, 512 * 1024 * 1024, 1024 * 1024 * 1024 - PAGE_SIZE],
        ),
    ],
)
@pytest.mark.parametrize("readahead", [False, True])
def test_mmap_multiple_pages(
    io_recorder, ioflame_process, filename, offsets, readahead
):
    m = io_recorder.open_mmap(f"data1/{filename}", readahead=readahead)

    for offset in offsets:
        # btrfs can de-facto read all bytes of 1mb in the first read due to its massive readahead.
        # skip extra accounted reads with this hack
        if offset > m.read_bytes:
            m.read(PAGE_SIZE, offset=offset)

    stop_and_compare(io_recorder, ioflame_process)


def test_mmap_partial(io_recorder, ioflame_process):
    m = io_recorder.open_mmap("data1/1gb")

    m.read(100, offset=0)
    m.read(100, offset=3 * 1024 * 1024)
    m.read(1, offset=m.size - PAGE_SIZE)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("readahead", [False, True])
def test_mmap_multiple_files(io_recorder, ioflame_process, readahead):
    m1b = io_recorder.open_mmap("data1/1b", readahead=readahead)
    m1b.read()

    m1kb = io_recorder.open_mmap("data2/1kb", readahead=readahead)
    m1kb.read()

    m1mb = io_recorder.open_mmap("data1/1mb", readahead=readahead)
    m1mb.read(PAGE_SIZE, offset=0)
    m1mb.read(
        100,
        offset=512 * 1024,
        tracked_bytes=None if m1mb.read_bytes <= 512 * 1024 else 0,
    )
    m1mb.read(
        PAGE_SIZE,
        offset=1024 * 1024 - PAGE_SIZE,
        tracked_bytes=None if m1mb.read_bytes <= 1024 * 1024 - PAGE_SIZE else 0,
    )

    m1gb = io_recorder.open_mmap("data2/1gb", readahead=readahead)
    m1gb.read(1, offset=1024 * 1024 * 1024 - 1)
    m1gb.read(PAGE_SIZE, offset=0)
    m1gb.read(PAGE_SIZE, offset=512 * 1024 * 1024)
    m1gb.read(PAGE_SIZE, offset=900 * 1024 * 1024)

    stop_and_compare(io_recorder, ioflame_process)


def test_mmap_boundary(io_recorder, ioflame_process):
    m = io_recorder.open_mmap("data1/1mb")
    m.read(4000, offset=100)
    stop_and_compare(io_recorder, ioflame_process)


def test_mmap_same_file(io_recorder, ioflame_process):
    m1 = io_recorder.open_mmap("data1/1gb")
    m2 = io_recorder.open_mmap("data1/1gb")

    m1.read(PAGE_SIZE, offset=0)
    m2.read(PAGE_SIZE, offset=2 * m1.read_bytes)
    m1.read(PAGE_SIZE, offset=PAGE_SIZE, tracked_bytes=0)

    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("size", [4096, 1048576])
@pytest.mark.parametrize(
    "sync_method", [SyncMethod.FSYNC, SyncMethod.FDATASYNC, SyncMethod.BACKGROUND]
)
def test_mmap_write(
    io_recorder, ioflame_process, write_dir, writeback_sysctl, size, sync_method
):
    m = io_recorder.open_mmap(f"{write_dir}/write_{size}", create_size=size)
    data = b"\x00" * size
    m.write(data)
    if sync_method == SyncMethod.BACKGROUND:
        set_aggressive_writeback(size)
    m.sync(sync_method)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("sync_method", [SyncMethod.FSYNC, SyncMethod.FDATASYNC])
@pytest.mark.parametrize("delete", [False, True])
def test_mmap_write_and_read(
    io_recorder, ioflame_process, write_dir, writeback_sysctl, sync_method, delete
):
    size = 64 * 1024 * 1024
    m = io_recorder.open_mmap(f"{write_dir}/write_read_file", create_size=size)
    m2 = io_recorder.open_mmap(f"{write_dir}/write_read_file")
    data = b"\x00" * size
    m.write(data)
    m.sync(sync_method)
    if delete:
        m.delete()
    m.close()

    # to ensure we don't read cached and thus untracked data
    drop_pagecache()
    m2.read()
    stop_and_compare(io_recorder, ioflame_process)
