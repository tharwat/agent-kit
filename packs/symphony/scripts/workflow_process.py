# Copyright 2026 Tharwat Abdul-Malik. Part of agent-kit (MIT License).
"""A parent-lifetime pipe stops owned process groups after controller death, including SIGKILL."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time


def stop_group(process):
    # Callers allow at least two seconds before killing this guardian. Leader waiting
    # and descendant probing share one grace period; cleanup must finish inside it.
    until = time.monotonic() + 1
    try:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=max(0.01, until - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        # The leader can exit before background children. Reaping the leader is insufficient.
        while time.monotonic() < until:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                # Exiting groups can be temporarily unobservable on macOS. Keep waiting;
                # permission denial never counts as proof of cleanup or skips forced termination.
                pass
            time.sleep(0.02)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=0.5)
    except ProcessLookupError:
        pass


class GuardedProcess(subprocess.Popen):
    def __init__(self, argv, *, deadline, **kwargs):
        reader, writer = os.pipe()
        self.parent_writer = writer
        kwargs.pop('start_new_session', None)
        kwargs.pop('pass_fds', None)
        command = [sys.executable, '-B', str(Path(__file__).resolve()), str(reader), str(deadline), json.dumps(argv)]
        try:
            super().__init__(command, pass_fds=(reader,), start_new_session=True, **kwargs)
        except BaseException:
            os.close(writer)
            self.parent_writer = None
            raise
        finally:
            os.close(reader)

    def wait(self, *args, **kwargs):
        result = super().wait(*args, **kwargs)
        self.close_parent()
        return result

    def close_parent(self):
        if self.parent_writer is not None:
            os.close(self.parent_writer)
            self.parent_writer = None


def guard(reader, deadline, argv):
    process = None
    cancellation = 0

    def terminate(signum, frame):
        nonlocal cancellation
        # Signal handlers only record intent. Raising here can skip finally during
        # watcher startup or interrupt cleanup itself; locks here can deadlock.
        cancellation = signum

    def parent_lifetime():
        try:
            while os.read(reader, 1):
                pass
        finally:
            terminate(signal.SIGTERM, None)

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        # Install non-raising handlers before creating anything that needs cleanup.
        process = subprocess.Popen(argv, start_new_session=True)
        watcher = threading.Thread(target=parent_lifetime, daemon=True)
        watcher.start()
        while process.poll() is None:
            if time.time() >= deadline:
                return 124
            if cancellation:
                return 128 + cancellation
            time.sleep(min(0.02, max(0, deadline - time.time())))
        return process.returncode
    finally:
        # Recorded cancellation cannot interrupt or restart this single cleanup.
        if process is not None:
            stop_group(process)


if __name__ == '__main__':
    raise SystemExit(guard(int(sys.argv[1]), float(sys.argv[2]), json.loads(sys.argv[3])))
