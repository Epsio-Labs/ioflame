import pytest

from .io_helpers import PAGE_SIZE
from .utils import stop_and_compare


@pytest.mark.parametrize(
    "filename",
    [
        "1b",
        "1kb",
        "1mb",
        "1gb",
    ],
)
@pytest.mark.parametrize("direct", [False, True])
def test_read_entire_file(io_recorder, ioflame_process, filename, direct):
    f = io_recorder.open(f"data1/{filename}", "rb", direct=False, readahead=True)
    f.read()
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("filename", ["1b", "1kb", "1mb", "1gb"])
@pytest.mark.parametrize("direct", [False, True])
def test_read_first_page(io_recorder, ioflame_process, filename, direct):
    f = io_recorder.open(f"data1/{filename}", "rb", direct=direct, readahead=not direct)
    f.read(PAGE_SIZE)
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
@pytest.mark.parametrize("direct", [False, True])
def test_read_multiple_pages(io_recorder, ioflame_process, filename, offsets, direct):
    f = io_recorder.open(f"data1/{filename}", "rb", direct=direct, readahead=not direct)

    for offset in offsets:
        data = f.read(PAGE_SIZE, offset=offset)
        assert (
            len(data) == PAGE_SIZE
        ), f"Expected to read PAGE_SIZE bytes at offset {offset}"

    stop_and_compare(io_recorder, ioflame_process)


def test_read_partial(io_recorder, ioflame_process):
    f = io_recorder.open("data1/1mb", "rb")
    # read from start, middle and last page of file
    f.read(100, offset=0)
    f.read(100, offset=512 * 1024)
    f.read(1, offset=1024 * 1024 - PAGE_SIZE)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("direct", [False, True])
def test_read_multiple_entire_files(io_recorder, ioflame_process, direct):
    files = ["1b", "1kb", "1mb", "1gb"]

    for filename in files:
        f1 = io_recorder.open(
            f"data1/{filename}", "rb", direct=direct, readahead=not direct
        )
        f1.read()
        f2 = io_recorder.open(
            f"data2/{filename}", "rb", direct=direct, readahead=not direct
        )
        f2.read()

    stop_and_compare(io_recorder, ioflame_process)


def test_read_multiple_files(io_recorder, ioflame_process):
    f1b = io_recorder.open("data1/1b", "rb")
    f1b.read()
    f1kb = io_recorder.open("data1/1kb", "rb")
    f1kb.read()
    f1mb = io_recorder.open("data1/1mb", "rb")
    # first, middle and last
    f1mb.read(PAGE_SIZE, offset=0)
    f1mb.read(100, offset=512 * 1024)
    f1mb.read(PAGE_SIZE, offset=1024 * 1024 - PAGE_SIZE)

    f1gb = io_recorder.open("data1/1gb", "rb")
    f1gb.read(1, offset=1024 * 1024 * 1024 - 1)
    f1gb.read(PAGE_SIZE, offset=0)
    f1gb.read(PAGE_SIZE, offset=512 * 1024 * 1024)
    f1gb.read(PAGE_SIZE, offset=900 * 1024 * 1024)

    stop_and_compare(io_recorder, ioflame_process)


def test_cached_read(io_recorder, ioflame_process):
    f = io_recorder.open("data1/1mb", "rb")
    f.read(PAGE_SIZE)
    # read the same page again - should be cached, so don't track
    f.read(PAGE_SIZE, offset=0, manually_tracked_bytes=0)

    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("direct", [False, True])
def test_multiple_consecutive_pages(io_recorder, ioflame_process, direct):
    f = io_recorder.open("data1/1mb", "rb", direct=direct, readahead=False)
    for i in range(0, 8, 2):
        f.read(2 * PAGE_SIZE, offset=i * PAGE_SIZE)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("readahead", [False, True])
def test_readv(io_recorder, ioflame_process, readahead):
    mb = io_recorder.open("data1/1mb", "rb", readahead=readahead)
    gb = io_recorder.open("data1/1gb", "rb", readahead=readahead)

    buffers = [bytearray(PAGE_SIZE), bytearray(2 * PAGE_SIZE), bytearray(100)]
    mb.readv(buffers)
    gb.readv(buffers)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("direct", [False, True])
def test_truncated_read(io_recorder, ioflame_process, direct):
    # Open 64mb_truncated, read the entire file. Since 63MB of it are not allocated, but the final 1MB is,
    # we should only see reads for the final 1MB.
    f = io_recorder.open(
        "data1/64mb_truncated", "rb", direct=direct, readahead=not direct
    )
    f.read(manually_tracked_bytes=1048576)
    stop_and_compare(io_recorder, ioflame_process)
