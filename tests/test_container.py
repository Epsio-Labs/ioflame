from pathlib import Path

import docker

from .io_helpers import IORecording
from .utils import drop_pagecache, stop_and_compare


class ManualOperation(IORecording):
    def __init__(self, path, read_bytes=0, written_bytes=0):
        self.path = path
        self.read_bytes = read_bytes
        self.written_bytes = written_bytes


def test_container_io(io_recorder, ioflame_process, test_fs_root):
    client = docker.from_env()
    command = """
    cat /data/1gb > /dev/null
    dd if=/dev/zero of=/data/container_test bs=1M count=64 oflag=direct
    """

    io_recorder.track_operation(
        ManualOperation(path=Path("/data/1gb"), read_bytes=1024**3)
    )

    io_recorder.track_operation(
        ManualOperation(
            path=Path("/data/container_test"),
            written_bytes=64 * 1024**2,
        )
    )

    drop_pagecache()
    container = client.containers.run(
        image="ubuntu:22.04",
        command=["bash", "-c", command],
        volumes={str(test_fs_root / "data1"): {"bind": "/data", "mode": "rw"}},
        detach=True,
    )

    try:
        container.wait(timeout=30)
    finally:
        container.stop()
        container.remove()

    stop_and_compare(io_recorder, ioflame_process)
