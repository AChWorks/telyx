# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Reusable synthetic test fixtures; no collected tests."""
import io
import os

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
