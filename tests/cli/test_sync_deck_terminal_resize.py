"""POSIX terminal resize behavior for SyncDeckApp on a real PTY."""

from __future__ import annotations

import errno
import fcntl
import json
import os
import pty
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import pytest

import dotman
from tests.helpers import write_sync_repository

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX PTY / LinuxDriver only")

SRC_DIR = Path(dotman.__file__).resolve().parent.parent
WAIT_SECONDS = 8.0
RESIZE_WAIT_SECONDS = 2.0

QUERY_2048 = b"\x1b[?2048$p"
REPLY_2048_RESET = b"\x1b[?2048;2$y"
ENABLE_2048 = b"\x1b[?2048h"
ENABLE_PIXEL_MOUSE = b"\x1b[?1016h"
SGR_MOUSE_PRESS = b"\x1b[<0;10;5M"
INITIAL_RENDER_MARKER = b"Sync Command Deck"

STRIPPED_ENV_VARS = (
    "TERM_PROGRAM",
    "LC_TERMINAL",
    "COLUMNS",
    "LINES",
)

CHILD = """\
import json
import pathlib
import sys
from textual import events, on
from dotman.engine import DotmanEngine
from dotman.sync_deck import CommandDeck, SyncDeckApp

config_path = pathlib.Path(sys.argv[1])
resize_log = pathlib.Path(sys.argv[2])
mouse_log = pathlib.Path(sys.argv[3])


class _ObservedSyncDeckApp(SyncDeckApp):
    @on(events.Resize)
    def _record_resize(self, event: events.Resize) -> None:
        record = {
            "width": event.size.width,
            "height": event.size.height,
        }
        with resize_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\\n")
            handle.flush()

    @on(events.MouseDown)
    def _record_mouse_down(self, event: events.MouseDown) -> None:
        record = {
            "screen_x": event.screen_x,
            "screen_y": event.screen_y,
            "button": event.button,
        }
        with mouse_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\\n")
            handle.flush()


engine = DotmanEngine.from_config_path(config_path)
with engine.open_sync_session(engine.resolve_sync_scope([]), preview=True) as session:
    app = _ObservedSyncDeckApp(CommandDeck(session, use_color=False))
    app.run()
    if app.return_code:
        sys.exit(app.return_code)
"""


class _PtySession:
    def __init__(self, tmp_path: Path, *, cols: int = 80, rows: int = 24) -> None:
        self.config_path = write_sync_repository(
            tmp_path,
            [("one", "push-only", b"repo", b"live", "")],
        )
        self.resize_log = tmp_path / "resizes.jsonl"
        self.mouse_log = tmp_path / "mouse.jsonl"
        self.child_script = tmp_path / "run_deck.py"
        self.child_script.write_text(CHILD, encoding="utf-8")

        self.master, slave = pty.openpty()
        self.output = bytearray()
        try:
            self.set_winsize(cols=cols, rows=rows)
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in STRIPPED_ENV_VARS and not k.startswith("TEXTUAL_")
            }
            for env_key, dirname in (
                ("HOME", "isolated-home"),
                ("XDG_CONFIG_HOME", "xdg-config"),
                ("XDG_DATA_HOME", "xdg-data"),
                ("XDG_STATE_HOME", "state"),
            ):
                isolated_dir = tmp_path / dirname
                isolated_dir.mkdir(parents=True, exist_ok=True)
                env[env_key] = str(isolated_dir)
            env["PYTHONPATH"] = str(SRC_DIR)
            env["TERM"] = "xterm-256color"
            self.proc = subprocess.Popen(
                [
                    sys.executable,
                    str(self.child_script),
                    str(self.config_path),
                    str(self.resize_log),
                    str(self.mouse_log),
                ],
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                start_new_session=True,
            )
        except BaseException:
            os.close(self.master)
            raise
        finally:
            os.close(slave)

    def set_winsize(self, *, cols: int, rows: int) -> None:
        fcntl.ioctl(
            self.master,
            termios.TIOCSWINSZ,
            struct.pack("HHHH", rows, cols, 0, 0),
        )

    def drain(self, timeout: float = 0.02) -> None:
        while select.select([self.master], [], [], timeout)[0]:
            try:
                chunk = os.read(self.master, 65536)
            except OSError as exc:
                if exc.errno == errno.EIO:
                    return
                raise
            if not chunk:
                return
            self.output.extend(chunk)
            timeout = 0.0

    def send(self, data: bytes) -> None:
        os.write(self.master, data)

    def resizes(self) -> list[dict[str, int]]:
        if not self.resize_log.exists():
            return []
        lines = self.resize_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def mouse_downs(self) -> list[dict[str, int]]:
        if not self.mouse_log.exists():
            return []
        lines = self.mouse_log.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def wait_for_mouse_down(
        self,
        *,
        count: int = 1,
        timeout: float = RESIZE_WAIT_SECONDS,
    ) -> list[dict[str, int]]:
        deadline = time.monotonic() + timeout
        while True:
            self.drain()
            seen = self.mouse_downs()
            if len(seen) >= count:
                return seen
            assert self.proc.poll() is None, (
                f"SyncDeckApp exited ({self.proc.returncode}) before {count} MouseDown event(s); "
                f"seen: {seen}"
            )
            assert time.monotonic() < deadline, (
                f"timed out waiting for {count} MouseDown event(s); seen: {seen}"
            )

    def wait_for_output(
        self,
        needle: bytes,
        *,
        start: int = 0,
        timeout: float = WAIT_SECONDS,
    ) -> int:
        deadline = time.monotonic() + timeout
        while True:
            found = self.output.find(needle, start)
            if found != -1:
                return found
            self.drain()
            found = self.output.find(needle, start)
            if found != -1:
                return found
            assert self.proc.poll() is None, (
                f"SyncDeckApp exited ({self.proc.returncode}) before emitting {needle!r}\n"
                f"output tail: {bytes(self.output[-2000:])!r}"
            )
            assert time.monotonic() < deadline, (
                f"timed out waiting for {needle!r}\n"
                f"output tail: {bytes(self.output[-2000:])!r}"
            )

    def wait_for_resize(
        self,
        *,
        width: int,
        height: int,
        timeout: float = RESIZE_WAIT_SECONDS,
    ) -> dict[str, int]:
        deadline = time.monotonic() + timeout
        while True:
            self.drain()
            for entry in self.resizes():
                if entry["width"] == width and entry["height"] == height:
                    return entry
            assert self.proc.poll() is None, (
                f"SyncDeckApp exited ({self.proc.returncode}) before resize {(width, height)}; "
                f"seen resizes: {self.resizes()}"
            )
            assert time.monotonic() < deadline, (
                f"timed out waiting for resize {(width, height)}; "
                f"seen resizes: {self.resizes()}"
            )

    def quit_and_collect(self) -> bytes:
        self.send(b"q")
        deadline = time.monotonic() + WAIT_SECONDS
        while self.proc.poll() is None:
            self.drain()
            assert time.monotonic() < deadline, "timed out waiting for SyncDeckApp to quit"
        self.drain(timeout=0.05)
        assert self.proc.returncode == 0, (
            f"SyncDeckApp exited with {self.proc.returncode}\n"
            f"output tail: {bytes(self.output[-2000:])!r}"
        )
        return bytes(self.output)

    def close(self) -> None:
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
        finally:
            os.close(self.master)


def test_sync_deck_skips_mode_2048_and_uses_sigwinch_and_cell_mouse(
    tmp_path: Path,
) -> None:
    session = _PtySession(tmp_path, cols=80, rows=24)
    try:
        session.wait_for_resize(width=80, height=24, timeout=WAIT_SECONDS)
        session.wait_for_output(INITIAL_RENDER_MARKER)

        # Unsolicited DECRPM 2048 positive reply must be ignored; follow with
        # a cell-coordinate mouse press as a PTY barrier before SIGWINCH fires.
        session.send(REPLY_2048_RESET + SGR_MOUSE_PRESS)
        seen = session.wait_for_mouse_down(count=1)
        assert (seen[0]["screen_x"], seen[0]["screen_y"]) == (9, 4)

        session.set_winsize(cols=110, rows=34)
        os.kill(session.proc.pid, signal.SIGWINCH)
        session.wait_for_resize(width=110, height=34)

        output = session.quit_and_collect()
        assert QUERY_2048 not in output, "must not query Mode 2048"
        assert ENABLE_2048 not in output, "must not enable Mode 2048"
        assert ENABLE_PIXEL_MOUSE not in output, "must not enable SGR pixel mouse mode"
    finally:
        session.close()
