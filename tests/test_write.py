import pytest

from .io_helpers import SyncMethod, set_aggressive_writeback
from .utils import stop_and_compare


@pytest.mark.parametrize("size", [1, 1024, 1048576, 8388608, 8389632, 67108864])
@pytest.mark.parametrize(
    "sync_method", [SyncMethod.FSYNC, SyncMethod.FDATASYNC, SyncMethod.BACKGROUND]
)
@pytest.mark.parametrize("direct", [False, True])
def test_write_new_files(
    io_recorder, ioflame_process, write_dir, writeback_sysctl, size, sync_method, direct
):
    """Test writing new files of various sizes with different sync methods"""
    if direct and sync_method == SyncMethod.BACKGROUND:
        pytest.skip("direct i/o with background writeback makes no sense")

    if sync_method == SyncMethod.BACKGROUND:
        set_aggressive_writeback(size // 16)

    f = io_recorder.open(f"{write_dir}/write_{size}", "wb", direct=direct)
    data = b"\x00" * size
    f.write(data)
    f.sync(sync_method)
    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize(
    "sync_method", [SyncMethod.FSYNC, SyncMethod.FDATASYNC, SyncMethod.BACKGROUND]
)
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("sync_all_at_end", [False, True])
def test_append(
    io_recorder,
    ioflame_process,
    write_dir,
    writeback_sysctl,
    sync_method,
    direct,
    sync_all_at_end,
):
    """Test appending to a file, growing it from 1KB to 64KB to 8MB to 64MB+1KB"""
    if direct and sync_method == SyncMethod.BACKGROUND:
        pytest.skip("direct i/o with background writeback makes no sense")

    if sync_method == SyncMethod.BACKGROUND:
        set_aggressive_writeback(1 * 1024 * 1024)

    f = io_recorder.open(f"{write_dir}/append_file", "wb", direct=direct)
    f.write(b"\x00" * 1024)
    if not sync_all_at_end:
        f.sync(sync_method)
    f.close()

    f = io_recorder.open(f"{write_dir}/append_file", "ab", direct=direct)
    f.write(b"\x00" * (64 * 1024 - 1024))
    if not sync_all_at_end:
        f.sync(sync_method)
    f.close()

    f = io_recorder.open(f"{write_dir}/append_file", "ab", direct=direct)
    f.write(b"\x00" * (8 * 1024 * 1024 - 64 * 1024))
    if not sync_all_at_end:
        f.sync(sync_method)
    f.close()

    f = io_recorder.open(f"{write_dir}/append_file", "ab", direct=direct)
    f.write(b"\x00" * (64 * 1024 * 1024 + 1024 - 8 * 1024 * 1024))
    f.sync(sync_method)
    f.close()

    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("direct", [False, True])
def test_truncate(io_recorder, ioflame_process, write_dir, direct):
    f = io_recorder.open(f"{write_dir}/truncate_file", "wb", direct=direct)
    f.write(b"\x00" * (1024 * 1024))
    f.sync(SyncMethod.FSYNC)
    f.close()
    f = io_recorder.open(f"{write_dir}/truncate_file", "wb", direct=direct)
    f.write(b"\x00" * 1024)
    f.sync(SyncMethod.FDATASYNC)
    f.close()

    stop_and_compare(io_recorder, ioflame_process)


@pytest.mark.parametrize("direct", [False, True])
def test_increase_size(io_recorder, ioflame_process, write_dir, direct):
    f = io_recorder.open(f"{write_dir}/increase_file", "wb", direct=direct)
    f.write(b"\x00" * 1024)
    f.sync(SyncMethod.FSYNC)
    f.close()
    f = io_recorder.open(f"{write_dir}/increase_file", "wb", direct=direct)
    f.write(b"\x00" * (1024 * 1024))
    f.sync(SyncMethod.FDATASYNC)
    f.close()

    stop_and_compare(io_recorder, ioflame_process)
