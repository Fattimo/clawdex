#!/usr/bin/python3
"""Manage only this footer's timed caffeinate process, across mod reloads."""
import fcntl
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def monotonic():
    # Apple's Python 3.9 time.monotonic() has a per-process origin. This
    # native uptime clock shares its origin across short-lived helpers.
    return time.clock_gettime(time.CLOCK_UPTIME_RAW)


class Controller:
    def __init__(self, directory=None, owner=None):
        self.directory = directory or Path(__file__).resolve().parents[2] / "data" / "caffeinate"
        self.owner = owner or os.getppid()
        self.path = self.directory / "state.json"

    @staticmethod
    def alive(state):
        pid = state.get("pid")
        argv = state.get("argv")
        if not isinstance(pid, int) or pid <= 1 or not isinstance(argv, list):
            return False
        if len(argv) != 6 or argv[:3] != ["/usr/bin/caffeinate", "-di", "-t"] or argv[4] != "-w":
            return False
        result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True)
        return result.returncode == 0 and result.stdout.strip() == " ".join(argv)

    @classmethod
    def terminate(cls, state):
        if cls.alive(state):
            try:
                os.kill(state["pid"], signal.SIGTERM)
            except ProcessLookupError:
                pass

    def save(self, state):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state))
        temporary.replace(self.path)

    def command(self, action):
        if action not in ("status", "extend", "stop"):
            raise ValueError("Expected status, extend or stop")
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                state = json.loads(self.path.read_text())
            except (FileNotFoundError, ValueError):
                state = {}
            if not isinstance(state, dict) or not self.alive(state):
                state = {}
            if action == "stop":
                self.terminate(state)
                state = {}
                self.save(state)
            elif action == "extend":
                now = monotonic()
                deadline = max(now, state.get("deadline", 0)) + 3600 if state else now + 3600
                argv = ["/usr/bin/caffeinate", "-di", "-t", str(math.ceil(deadline - now)), "-w", str(self.owner)]
                replacement = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, start_new_session=True)
                candidate = {"pid": replacement.pid, "deadline": deadline, "argv": argv, "owner": self.owner}
                try:
                    # Establish both new assertions before releasing the old ones.
                    for _ in range(25):
                        assertions = subprocess.run(["/usr/bin/pmset", "-g", "assertions"],
                                                    capture_output=True, text=True, timeout=1).stdout
                        lines = [line for line in assertions.splitlines() if f"pid {replacement.pid}(caffeinate)" in line]
                        if any("PreventUserIdleDisplaySleep" in line for line in lines) and any("PreventUserIdleSystemSleep" in line for line in lines):
                            break
                        if replacement.poll() is not None:
                            raise RuntimeError("caffeinate exited before keeping the Mac awake")
                        time.sleep(0.04)
                    else:
                        raise RuntimeError("Could not confirm caffeinate sleep assertions")
                    self.save(candidate)
                except BaseException:
                    replacement.terminate()
                    replacement.wait(timeout=1)
                    raise
                self.terminate(state)
                state = candidate
            remaining = max(0, state.get("deadline", 0) - monotonic())
            return {"active": bool(state), "minutes": max(1, math.ceil(remaining / 60)) if state else 0,
                    "pid": state.get("pid"), "deadline": state.get("deadline"), "owner": state.get("owner")}


if __name__ == "__main__":
    try:
        print(json.dumps(Controller().command(sys.argv[1])))
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
