# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
import errno
import fcntl
import io
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time

from telyx.terminal import Terminal

class TTY(io.StringIO):
    def isatty(self):
        return True


def scripted(text, *, tty=False, columns=80, rows=24, env=None):
    stream = TTY if tty else io.StringIO
    output = stream()
    terminal = Terminal(stream(text), output,
                        env={"TERM": "xterm-256color"} if env is None else env,
                        size=lambda: os.terminal_size((columns, rows)))
    return terminal, output



def interactive_script(values, *, columns=80, rows=24):
    """Drive real fullscreen rendering, advancing only explicit read-only pages.

    Each input frame is captured before acknowledgement or the next scripted
    choice. An unexpected choice consumes a value and exposes the mismatch.
    """
    output = TTY()
    frames = []
    terminal = None

    class PagedInput(TTY):
        def readline(self, *args):
            frame = output.getvalue().split("\x1b[2J\x1b[H")[-1]
            frames.append(frame)
            if terminal.lines_written + 1 > rows:
                raise AssertionError(f"Active frame exceeds {rows} rows: {frame!r}")
            title = terminal.last_title or ""
            if title.startswith("More (") or title in (
                    "Press Enter to return", "Enter: continue | 0: cancel"):
                return "\n"
            return super().readline(*args)

    terminal = Terminal(PagedInput("\n".join(values) + "\n"), output,
                        env={"TERM": "xterm", "NO_COLOR": "1"},
                        size=lambda: os.terminal_size((columns, rows)))
    return terminal, output, frames


def pty_run(command, *, columns=80, rows=24, env=None, timeout=15, input_text=None):
    """Actual PTY; optionally supply scripted interactive input."""
    master, slave = pty.openpty()
    process = None
    data = bytearray()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL if input_text is None else slave, stdout=slave,
                                   stderr=slave, env=env, start_new_session=True)
        os.close(slave)
        slave = None
        if input_text is not None:
            os.write(master, input_text.encode())
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("PTY report did not complete")
            readable, _, _ = select.select([master], [], [], remaining)
            if not readable:
                raise TimeoutError("PTY report produced no terminal EOF")
            try:
                chunk = os.read(master, 65536)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            data.extend(chunk)
        return process.wait(timeout=5), data.decode("utf-8").replace("\r\n", "\n")
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if slave is not None:
            os.close(slave)
        os.close(master)


def cli_pty(self, command, interactions):
    master, slave = pty.openpty()
    proc = None
    transcript = bytearray()
    try:
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 110, 0, 0))
        proc = subprocess.Popen(
            [sys.executable, "-m", "telyx.cli", "--state", str(self.state), command],
            stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
            env={**os.environ, "TERM": "xterm-256color", "NO_COLOR": "1"})
        os.close(slave)
        slave = None
        cursor = 0
        for marker, reply in interactions:
            deadline = time.monotonic() + 10
            while transcript.find(marker, cursor) < 0:
                remaining = deadline - time.monotonic()
                self.assertGreater(remaining, 0, bytes(transcript))
                readable, _, _ = select.select([master], [], [], remaining)
                self.assertTrue(readable, bytes(transcript))
                transcript.extend(os.read(master, 65536))
            cursor = transcript.index(marker, cursor) + len(marker)
            os.write(master, reply)
        self.assertEqual(proc.wait(timeout=10), 0)
        while True:
            readable, _, _ = select.select([master], [], [], 0)
            if not readable:
                break
            try:
                chunk = os.read(master, 65536)
                if not chunk:
                    break
                transcript.extend(chunk)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
        self.assertIn(b"\x1b[?1049h", transcript)
        self.assertIn(b"\x1b[?1049l", transcript)
        return transcript
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        os.close(master)
        if slave is not None:
            os.close(slave)
