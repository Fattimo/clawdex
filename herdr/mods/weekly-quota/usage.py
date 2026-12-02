"""Query weekly Claude and Codex usage windows for the footer."""
import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
from pathlib import Path
from shutil import which
from threading import Timer
from time import monotonic, time

def claude_weekly_percent(output):
    # Positioning escapes can separate words in the CLI's terminal rendering.
    text = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b" ", output)
    match = re.search(rb"Current\s+week\s+\(all\s+models\)\s+"
                      rb"[^\r\n%0-9]*(\d{1,3})%\s+used", text)
    if match and int(match[1]) <= 100:
        return int(match[1])


def fetch_claude_weekly(state):
    binary = which("claude") or str(Path.home() / ".local/bin/claude")
    # Ask the subscription CLI for its own usage, independent of API-key panes.
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "KITTY_WINDOW_ID", "KITTY_LISTEN_ON"):
        env.pop(key, None)
    try:
        cwd = Path.home() / "Projects/app"
        master, slave = pty.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
            with subprocess.Popen([binary, "--safe-mode", "--strict-mcp-config", "/usage"],
                                  stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd,
                                  start_new_session=True) as client:
                try:
                    deadline = monotonic() + 15
                    output = bytearray()
                    while client.poll() is None and len(output) < 512_000:
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            break
                        if not select.select([master], [], [], min(1, remaining))[0]:
                            continue
                        output.extend(os.read(master, 65536))
                        used = claude_weekly_percent(output)
                        if used is not None:
                            state["claude_cli"] = (used, time() + 900)
                            break
                finally:
                    client.kill()
        finally:
            os.close(master)
            os.close(slave)
    except (OSError, ValueError):
        pass


def codex_weekly_window(result):
    limits = (result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits") or {}
    for key in ("primary", "secondary"):
        window = limits.get(key) or {}
        if window.get("windowDurationMins") == 7 * 24 * 60:
            return window.get("usedPercent"), window.get("resetsAt")


def fetch_codex_weekly(state):
    # Run the signed-in CLI off the GUI thread. Only retain the weekly window.
    binary = which("codex") or str(Path.home() / ".local/bin/codex")
    try:
        with subprocess.Popen([binary, "app-server"], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as client:
            timeout = Timer(15, client.kill)
            timeout.start()
            try:
                def send(message):
                    client.stdin.write(json.dumps(message) + "\n")
                    client.stdin.flush()

                send({"id": 1, "method": "initialize", "params": {
                    "clientInfo": {"name": "herdr-weekly-quota", "version": "1"}}})
                for line in client.stdout:
                    reply = json.loads(line)
                    if "error" in reply:
                        break
                    if reply.get("id") == 1:
                        send({"method": "initialized"})
                        send({"id": 2, "method": "account/rateLimits/read", "params": {}})
                    elif reply.get("id") == 2:
                        state["Codex"] = codex_weekly_window(reply["result"])
                        break
            finally:
                client.kill()
                timeout.cancel()
    except (OSError, ValueError, KeyError, TypeError):
        pass



def weekly_used(window):
    if isinstance(window, (tuple, list)) and len(window) == 2:
        used, until = window
        if type(used) in (float, int) and 0 <= used <= 100 and type(until) in (float, int) and until > time():
            return round(used)
    return None


if __name__ == "__main__":
    state = {}
    if sys.argv[1] == "claude":
        fetch_claude_weekly(state)
        value = weekly_used(state.get("claude_cli"))
        if value is None:
            try:
                value = weekly_used(json.loads((Path.home() / ".clawdex/claude-weekly.json").read_text()))
            except (OSError, ValueError):
                pass
    elif sys.argv[1] == "codex":
        fetch_codex_weekly(state)
        value = weekly_used(state.get("Codex"))
    else:
        raise SystemExit(2)
    print(json.dumps(value))
