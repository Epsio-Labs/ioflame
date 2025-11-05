import fcntl
import json
import os
import signal
import subprocess
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
IOFLAME_BINARY = PROJECT_ROOT / "target" / "release" / "ioflame"

PAGE_SIZE = 4096


def wait_for_ioflame_ready(proc, timeout=10):
    start_time = time.time()
    stderr_content = ""

    fd = proc.stderr.fileno()
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    while time.time() - start_time < timeout:
        if proc.poll() is not None:
            raise RuntimeError(f"ioflame process died during startup: {stderr_content}")
        try:
            chunk = proc.stderr.read(1024)
            if chunk:
                stderr_content += chunk.decode("utf-8")
                if "Tracking file I/O statistics" in stderr_content:
                    return True
        except (IOError, BlockingIOError):
            pass

        time.sleep(0.1)

    return False


def drop_pagecache():
    subprocess.run(["sync"], check=True)
    subprocess.run(["sh", "-c", "echo 3 > /proc/sys/vm/drop_caches"], check=True)


class IoflameProcess:
    def __init__(self, binary_path):
        self.binary_path = binary_path
        self.proc = None

    def start(self):
        drop_pagecache()

        self.proc = subprocess.Popen(
            [str(self.binary_path), "--json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        if not wait_for_ioflame_ready(self.proc, timeout=10):
            self.proc.kill()
            self.proc.wait()
            raise RuntimeError("ioflame failed to start within timeout")
        time.sleep(1)

    def get_output(self):
        self.proc.send_signal(signal.SIGINT)
        try:
            stdout_data = self.proc.communicate(timeout=10)[0]
        except subprocess.TimeoutExpired as e:
            self.proc.terminate()
            raise e
        json_tree = json.loads(stdout_data.decode("utf-8"))
        return json_tree

    def terminate(self):
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=10)
            except subprocess.SubprocessError:
                self.proc.kill()
                self.proc.wait()


def stop_and_compare(io_recorder, ioflame_process):
    json_tree = ioflame_process.get_output()
    io_recorder.assert_matches_ioflame(json_tree)


def parse_ioflame_json(json_data):
    stats = {}

    def walk_tree(node, path_prefix=Path()):
        name = node.get("name", "")
        current_path = path_prefix / name if name else path_prefix

        if "children" in node:
            for child in node["children"]:
                walk_tree(child, current_path)
        else:
            stats[current_path] = {
                "read_bytes": node.get("read_bytes", 0),
                "written_bytes": node.get("written_bytes", 0),
            }

    walk_tree(json_data)
    return stats
