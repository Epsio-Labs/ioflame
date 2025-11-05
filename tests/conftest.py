import fcntl
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from .io_helpers import IORecorder
from .utils import IOFLAME_BINARY, IoflameProcess


@pytest.fixture
def ioflame_process():
    process = IoflameProcess(IOFLAME_BINARY)
    process.start()

    yield process

    process.terminate()


@pytest.fixture
def test_fs_root(tmp_path):
    fs_type = os.environ.get("IOFLAME_TEST_FS", "ext4")

    tests_dir = Path(__file__).parent
    fs_images_dir = tests_dir / "fs_images"
    img_path = fs_images_dir / f"{fs_type}.img"

    if not img_path.exists():
        print(f"Creating {fs_type} filesystem image...")
        create_script = tests_dir / "create_fs_image.sh"
        result = subprocess.run(
            [str(create_script), fs_type], capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Failed to create filesystem image: {result.stderr}")

    tmp_img = tmp_path / f"{fs_type}.img"
    print(f"Copying {img_path} to {tmp_img} for writable loop mount...")
    result = subprocess.run(
        ["cp", "--sparse=always", str(img_path), str(tmp_img)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Failed to copy filesystem image: {result.stderr}")

    mount_point = tmp_path / "mnt"
    mount_point.mkdir()
    args = ["mount", "-o", "loop,rw", str(tmp_img)]
    if fs_type == "btrfs":
        # see create_fs_image.sh for why we're doing this in btrfs
        args.extend(["-o", "max_inline=0"])

    result = subprocess.run(args + [str(mount_point)], capture_output=True, text=True)

    if result.returncode != 0:
        raise RuntimeError(f"Failed to mount filesystem: {result.stderr}")
    yield mount_point

    print(f" Unmounting {mount_point}")
    subprocess.run(["umount", str(mount_point)], check=True)
    if tmp_img.exists():
        tmp_img.unlink()


@pytest.fixture
def io_recorder(test_fs_root):
    with IORecorder(test_fs_root) as recorder:
        yield recorder


@pytest.fixture
def write_dir(test_fs_root):

    write_path = test_fs_root / "data_write"
    write_path.mkdir(exist_ok=True)
    yield write_path
    shutil.rmtree(write_path, ignore_errors=True)


@pytest.fixture
def writeback_sysctl():
    saved_values = {}
    # We restore dirty_background_ratio and dirty_ratio as there is no way to reset dirty bytes themselves
    for param in [
        "vm.dirty_background_ratio",
        "vm.dirty_ratio",
        "vm.dirty_writeback_centisecs",
    ]:
        result = subprocess.run(
            ["sysctl", "-n", param], capture_output=True, text=True, check=True
        )
        saved_values[param] = result.stdout.strip()

    yield

    for param, value in saved_values.items():
        subprocess.run(
            ["sysctl", "-w", f"{param}={value}"], check=True, stdout=subprocess.DEVNULL
        )
