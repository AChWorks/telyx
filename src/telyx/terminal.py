# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Small terminal presentation layer; never interpret provider text as terminal commands."""
from __future__ import annotations

from contextlib import contextmanager
import os
import getpass
import warnings
import shutil
import sys
import unicodedata

from .bot_api import redact


class Back(Exception):
    """Cancel the current interactive action."""


class EndInput(Exception):
    """The input stream was closed."""


def safe_text(value):
    # Remove terminal controls (including C1) and directional overrides;
    # retain ordinary Unicode, joiners and line breaks for multilingual text.
    value = redact(str(value)).replace("\r\n", "\n").replace("\t", "    ")
    return "".join(ch if ch == "\n" or (unicodedata.category(ch) not in ("Cc", "Cs")
                   and (unicodedata.category(ch) != "Cf" or ch in ("\u200c", "\u200d")))
                   else "\ufffd" for ch in value)


def cell_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def wrap(value, width):
    """Wrap at display-cell boundaries, preferring spaces; never discard text."""
    width = max(2, width)
    for line in safe_text(value).split("\n"):
        current = ""
        used = 0
        for ch in line:
            size = cell_width(ch)
            if used + size > width and current:
                split = current.rfind(" ")
                if split > 0:
                    yield current[:split]
                    current = current[split+1:]
                    used = sum(cell_width(c) for c in current)
                if used + size > width and current:
                    yield current
                    current, used = "", 0
            current += ch
            used += size
        yield current


class Terminal:
    colors = {"title": "1;36", "muted": "2", "success": "32", "warning": "33", "error": "31"}

    def __init__(self, stdin=None, stdout=None, *, env=None, size=None):
        self.stdin = sys.stdin if stdin is None else stdin
        self.stdout = sys.stdout if stdout is None else stdout
        self.env = os.environ if env is None else env
        self.fullscreen = (self.stdin.isatty() and self.stdout.isatty()
                           and self.env.get("TERM", "dumb") != "dumb")
        self.color = self.fullscreen and "NO_COLOR" not in self.env
        self.size = size or (lambda: shutil.get_terminal_size((80, 24)))
        self.lines_written = 0

    @property
    def width(self):
        return max(2, self.size().columns - 1)

    def raw(self, value):
        self.stdout.write(value)
        self.stdout.flush()

    def line(self, value="", role=None):
        for line in wrap(value, self.width):
            if self.color and role in self.colors:
                line = "\x1b[" + self.colors[role] + "m" + line + "\x1b[0m"
            self.raw(line + "\n")
            self.lines_written += 1

    @contextmanager
    def screen(self):
        if self.fullscreen:
            self.raw("\x1b[?1049h")
        try:
            yield
        finally:
            if self.fullscreen:
                self.raw("\x1b[0m\x1b[?1049l")

    def clear(self):
        if self.fullscreen:
            self.raw("\x1b[2J\x1b[H")
        else:
            self.line()
        self.lines_written = 0

    def read(self, prompt):
        self.line(prompt, "title")
        self.raw("> ")
        try:
            value = self.stdin.readline()
        except KeyboardInterrupt:
            self.line("Cancelled. Returning to the previous menu.", "warning")
            raise Back from None
        if value == "":
            raise EndInput()
        self.lines_written += 1
        return value.removesuffix("\n").removesuffix("\r")

    def ask(self, prompt, validate=lambda value: value, *, allow_empty=False, cancel=True):
        while True:
            try:
                value = self.read(prompt + (" (Enter to cancel)" if cancel else ""))
                if not value and cancel and not allow_empty:
                    raise Back()
                if not value and not allow_empty:
                    raise ValueError("A value is required.")
                return validate(value)
            except ValueError as exc:
                self.line(str(exc), "error")

    def choice(self, options, *, back="Back", prompt="Choose an option", redraw=None):
        if not options:
            self.line("There are no available choices.", "warning")
            raise Back()
        offset = 0
        previous = []
        while True:
            # Short terminals and long account/target lists need paging, not
            # truncated aliases or hidden choices. Keep their global indices.
            budget = self.size().lines - self.lines_written - 5
            if self.fullscreen and budget < 2:
                self.clear()
                self.line("Telyx | " + prompt, "title")
                budget = max(1, self.size().lines - self.lines_written - 5)
            end = len(options)
            if self.fullscreen:
                end, used = offset, 0
                while end < len(options):
                    height = len(list(wrap(f" {end+1:>2}. {options[end]}", self.width)))
                    if used + height > max(1, budget) and end > offset:
                        break
                    used += height
                    end += 1
            for index in range(offset, end):
                self.line(f" {index+1:>2}. {options[index]}")
            if offset or end < len(options):
                self.line(f"Showing {offset+1}-{end} of {len(options)} | n: next  p: previous", "muted")
            self.line(f"  0. {back}", "muted")
            while True:
                value = self.read(prompt).strip()
                if value == "0":
                    raise Back()
                if value.casefold() in ("n", "p") and (offset or end < len(options)):
                    if value.casefold() == "n" and end < len(options):
                        previous.append(offset)
                        offset = end
                    elif value.casefold() == "p" and previous:
                        offset = previous.pop()
                    else:
                        self.line("No more choices in that direction.", "warning")
                        continue
                    if redraw is not None:
                        redraw()
                    else:
                        self.clear()
                        self.line("Telyx | " + prompt, "title")
                    break
                try:
                    index = int(value)
                    if 1 <= index <= len(options):
                        return index - 1
                except ValueError:
                    pass
                self.line(f"Invalid choice. Enter 1-{len(options)}, or 0 to {back.lower()}.", "error")

    def secret(self, prompt, *, echo=False):
        if not (self.stdin.isatty() and self.stdout.isatty()):
            raise ValueError("Secret entry requires a trusted interactive terminal.")
        if echo:
            # Leave visible input to the terminal's own echo. Never write the
            # entered value to application output, diagnostics or history.
            value = self.read(prompt + " (Enter to cancel)")
            if not value:
                raise Back()
            return value
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                value = getpass.getpass(safe_text(prompt) + " (Enter to cancel): ", stream=self.stdout)
        except getpass.GetPassWarning:
            raise ValueError("This terminal cannot hide secret input.") from None
        except KeyboardInterrupt:
            raise Back() from None
        except EOFError:
            raise EndInput() from None
        if not value:
            raise Back()
        return value

    def pause(self):
        self.read("Press Enter to return")

    def show(self, title, lines):
        """Paginate only the display; preserve all returned evidence."""
        content = []
        for item in lines:
            line, role = item if isinstance(item, tuple) else (item, None)
            content.extend((part, role) for part in wrap(line, self.width))
        if not content:
            content = [("No records returned.", "muted")]
        index = 0
        while index < len(content):
            self.clear()
            self.line(title, "title")
            capacity = max(1, self.size().lines - 6) if self.fullscreen else len(content)
            for line, role in content[index:index+capacity]:
                self.line(line, role)
            index += capacity
            if index < len(content):
                if self.read(f"More ({index}/{len(content)} lines). Enter to continue; 0 to return") == "0":
                    return False
            else:
                self.pause()
        return True
