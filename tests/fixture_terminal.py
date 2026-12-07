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
