# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Small terminal presentation layer; never interpret provider text as terminal commands."""
from __future__ import annotations

from contextlib import contextmanager
import asyncio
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
        self.context = ""
        self.last_title = None

    @property
    def width(self):
        return max(2, self.size().columns - 1)

    def raw(self, value):
        self.stdout.write(value)
        self.stdout.flush()

    def line(self, value="", role=None):
        if role == "title":
            self.last_title = safe_text(value)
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
        self.last_title = None

    def read(self, prompt):
        if prompt:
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

    def height(self, value):
        return len(list(wrap(value, self.width)))

    def ask(self, prompt, validate=lambda value: value, *, allow_empty=False, cancel=True, empty_label="empty text"):
        suffix = (f" (Enter for {empty_label}; Ctrl+C to cancel)" if allow_empty else
                  " (Enter to cancel)" if cancel else " (Ctrl+C to cancel)")
        full_prompt = prompt + suffix
        error = None
        while True:
            current = full_prompt
            if self.fullscreen:
                rows = self.size().lines
                needed = self.height(current) + 1 + (self.height(error) if error else 0)
                if error or self.lines_written + needed > rows:
                    self.clear()
                if self.lines_written == 0:
                    context_rows = self.height(self.context) if self.context else 0
                    if needed + context_rows > rows:
                        if error:
                            self.diagnostic("Correct input", [(error, "error")])
                            error = None
                            needed = self.height(current) + 1
                        if needed + context_rows > rows:
                            # Long field descriptions or aliases remain
                            # readable without imposing an input-length cap.
                            if not self.show("Input field", ([self.context] if self.context else []) + [current], cancel=True):
                                raise Back()
                            self.clear()
                            current = "Enter value" + suffix
                            if self.height(current) + 1 > rows:
                                current = "Enter value"
                        elif self.context:
                            self.line(self.context, "muted")
                    elif self.context:
                        self.line(self.context, "muted")
            if error:
                self.line(error, "error")
                error = None
            value = self.read(current)
            if not value and cancel and not allow_empty:
                raise Back()
            try:
                if not value and not allow_empty:
                    raise ValueError("A value is required.")
                return validate(value)
            except ValueError as exc:
                error = str(exc)

    def guidance(self, title, lines):
        """Present guidance without overflowing an active compact frame."""
        lines = list(lines)
        if not lines:
            return
        if self.fullscreen and self.lines_written + sum(self.height(line) for line, _ in lines) + 2 > self.size().lines:
            self.diagnostic(title, lines)
        else:
            for line, role in lines:
                self.line(line, role)

    def diagnostic(self, title, lines):
        """Keep actionable details readable before returning to a draft."""
        if self.fullscreen:
            self.show(title, ([(self.context, "muted")] if self.context else []) + list(lines))
            self.clear()
        else:
            for item in lines:
                line, role = item if isinstance(item, tuple) else (item, None)
                self.line(line, role)

    def confirm(self, prompt, preview=()):
        """One decision, with the exact reviewed intent retained on every redraw."""
        try:
            return self.choice(["Apply", "Cancel"], prompt=prompt, preview=tuple(preview)) == 0
        except Back:
            return False

    def choice(self, options, *, back="Back", prompt="Choose an option", redraw=None, search=None,
               search_labels=None, preview=None):
        """Return the original index; separate search labels follow visible choices."""
        if not options:
            self.line("There are no available choices.", "warning")
            raise Back()
        offset = 0
        previous = []
        notice = None
        def menu_title():
            suffix = " | " + self.context
            return prompt[:-len(suffix)] if self.context and prompt.endswith(suffix) else prompt

        def heading():
            if preview is not None:
                return  # The complete preview is rendered by the next iteration.
            if redraw is not None:
                redraw()
            else:
                self.clear()

        if preview is not None and not self.fullscreen:
            for line, role in preview:
                self.line(line, role)
        while True:
            labels = [f" {index+1:>2}. {label}" for index, label in enumerate(options)]
            # On short screens preserve context, not duplicate branding, prompt
            # and separators. Account/target names are never clipped.
            compact = self.fullscreen and (self.size().lines <= 14 or self.width <= 42)
            paging = self.fullscreen and len(labels) > 1
            if compact:
                footer = "0 " + back
                if search is not None:
                    footer += " | s Find"
                if paging:
                    footer += " | n/p"
            else:
                footer = f"  0. {back}"
                if search is not None:
                    footer = "  s: Find an action\n" + footer
            height = self.height
            indicator = (f"Showing {len(options)}-{len(options)}/{len(options)}" if compact else
                         f"Showing {len(options)}-{len(options)} of {len(options)} | n: next  p: previous")
            reserve = height(footer) + 1 + (height(indicator) if paging else 0)
            title = menu_title()
            context = self.context if self.context and self.context not in title else ""
            notice_rows = height(notice[0]) if notice else 0
            titled = self.last_title in (title, "Telyx | " + title, prompt)
            if self.fullscreen:
                if preview is not None:
                    reviewed = [(title, "title")] + ([(context, "muted")] if context else []) + list(preview)
                    needed = sum(height(line) for line, _ in reviewed) + sum(height(label) for label in labels) + height(footer) + 1 + notice_rows
                    self.clear()
                    if needed > self.size().lines:
                        # A compact review is paged anew after invalid input.
                        # No decision is offered until the reviewed intent has
                        # been displayed; there is still only one Apply.
                        if not self.show("Review action", ([notice] if notice else []) + reviewed, cancel=True):
                            raise Back()
                        notice = None
                        notice_rows = 0
                        self.clear()
                        self.line("Apply reviewed action?", "title")
                        if context and self.lines_written + height(context) + sum(height(label) for label in labels) + height(footer) + 1 <= self.size().lines:
                            self.line(context, "muted")
                    else:
                        for line, role in reviewed:
                            self.line(line, role)
                    reserve = height(footer) + 1
                else:
                    needed = reserve + notice_rows + (0 if titled else height(title)) + height(labels[offset])
                    if not self.lines_written and context:
                        needed += height(context)
                    if self.lines_written + needed > self.size().lines:
                        self.clear()
                        minimal = [(title, "title")] + ([(context, "muted")] if context else [])
                        if sum(height(line) for line, _ in minimal) + reserve + notice_rows + height(labels[offset]) > self.size().lines:
                            # Preserve long scope/title or errors on a readable
                            # page instead of silently clipping an identity.
                            if not self.show("Menu context", ([notice] if notice else []) + minimal, cancel=True):
                                raise Back()
                            notice = None
                            notice_rows = 0
                            self.clear()
                            if 1 + reserve + height(labels[offset]) <= self.size().lines:
                                self.line("Select action", "title")
                        else:
                            for line, role in minimal:
                                self.line(line, role)
                    elif not titled:
                        self.line(title, "title")
                        if self.lines_written == height(title) and context:
                            self.line(context, "muted")
            if notice:
                self.line(*notice)
                notice = None
            budget = max(1, self.size().lines - self.lines_written - reserve)
            end = len(options)
            if self.fullscreen and height(labels[offset]) > budget:
                if not self.show("Review option", ([(context, "muted")] if context else []) +
                                 [(labels[offset], None)], cancel=True):
                    raise Back()
                self.clear()
                labels[offset] = f" {offset+1:>2}. Reviewed option"
                end = offset + 1
            elif self.fullscreen:
                end, used = offset, 0
                while end < len(options):
                    rows = height(labels[end])
                    if used + rows > budget and end > offset:
                        break
                    used += rows
                    end += 1
            for label in labels[offset:end]:
                self.line(label)
            if offset or end < len(options):
                if compact:
                    self.line(f"Showing {offset+1}-{end}/{len(options)}", "muted")
                else:
                    self.line(f"Showing {offset+1}-{end} of {len(options)} | n: next  p: previous", "muted")
            self.line(footer, "muted")
            while True:
                value = self.read("" if self.fullscreen else prompt).strip()
                if value == "0":
                    raise Back()
                if value.casefold() == "s" and search is not None:
                    try:
                        query = self.ask("Find an action (name or task words)")
                        indices = search(query)
                        if indices:
                            self.clear()
                            if not self.fullscreen:
                                self.line("Matching actions", "title")
                                if self.context:
                                    self.line(self.context, "muted")
                            choices = options if search_labels is None else search_labels
                            selected = self.choice([choices[i] for i in indices],
                                                   back="Back to all actions",
                                                   prompt="Matching actions | " + menu_title())
                            return indices[selected] + (len(options) if search_labels is not None else 0)
                        notice = ("No matching actions. Try shorter task words.", "warning")
                    except Back:
                        pass
                    heading()
                    break
                if value.casefold() in ("n", "p") and (offset or end < len(options)):
                    if value.casefold() == "n" and end < len(options):
                        previous.append(offset)
                        offset = end
                    elif value.casefold() == "p" and previous:
                        offset = previous.pop()
                    else:
                        notice = ("No more choices in that direction.", "warning")
                    heading()
                    break
                try:
                    index = int(value)
                    if 1 <= index <= len(options):
                        return index - 1
                except ValueError:
                    pass
                error = (f"Invalid choice. Use 1-{len(options)} or 0.", "error")
                if self.fullscreen:
                    notice = error
                    heading()
                    break
                self.line(*error)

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

    def require_login_qr(self):
        # QR is a short-lived login credential. Use the same trusted local
        # TTY boundary as secret entry, and a screen capable of erasing it.
        if not self.fullscreen:
            raise ValueError("QR login requires a trusted interactive terminal with screen support. Phone code remains available.")

    def login_qr_frame(self,matrix,network):
        # Render two square modules per cell with explicit black/white
        # foreground and background, independent of the terminal theme.
        # The matrix includes the encoder's four-module quiet zone.
        n=len(matrix)
        size=self.size()
        width=max(2,size.columns-1)
        # Calculate a consistent frame from one size snapshot.
        fit_width=max(n,width)
        instructions=list(wrap(f"Telyx | QR login ({network.title()} Network)",fit_width))
        instructions+=list(wrap("Telegram > Settings > Devices > Link Desktop Device",fit_width))
        instructions+=list(wrap("Enter or Ctrl+C: cancel | Refreshes at expiry",fit_width))
        rows=(n+1)//2
        self.clear()
        if n>width or rows+len(instructions)>size.lines:
            self.line(f"Resize terminal to at least {n+1} columns and {rows+len(instructions)} rows to scan.", "warning")
            self.line("Enter or Ctrl+C to cancel. Code refreshes at expiry.", "muted")
            return
        lines=instructions
        for y in range(0,n,2):
            lower=matrix[y+1] if y+1<n else [False]*n
            rendered=[]
            prior=None
            for top,bottom in zip(matrix[y],lower):
                color=(30 if top else 37,40 if bottom else 47)
                if color!=prior:
                    rendered.append(f"\x1b[{color[0]};{color[1]}m")
                    prior=color
                rendered.append("\u2580")
            lines.append("".join(rendered)+"\x1b[0m")
        # No trailing newline: a symbol fitting the final row must not
        # scroll its quiet zone or first finder patterns off the display.
        self.raw("\r\n".join(lines))
        self.lines_written=len(lines)

    async def wait_login_qr(self,matrix,network,accepted,deadline):
        self.require_login_qr()
        loop=asyncio.get_running_loop()
        fd=self.stdin.fileno()
        cancelled=loop.create_future()
        event=asyncio.create_task(accepted.wait())
        def input_ready():
            if cancelled.done():
                return
            try:
                data=os.read(fd,4096)
            except OSError:
                data=b""
            cancelled.set_result(bool(data))
            loop.remove_reader(fd)
        try:
            # Linux TTY canonical input: Enter (or EOF) can cancel without
            # blocking the native update loop or spawning a reader thread.
            loop.add_reader(fd,input_ready)
            size=None
            while True:
                if cancelled.done():
                    if cancelled.result():
                        raise Back()
                    raise EndInput()
                if accepted.is_set():
                    return
                remaining=deadline-loop.time()
                if remaining<=0:
                    return
                current=self.size()
                if current!=size:
                    self.login_qr_frame(matrix,network)
                    size=current
                # Redraw on resize only; no network polling or extra login
                # requests during the provider's current token lifetime.
                await asyncio.wait((event,cancelled),timeout=min(remaining,.5),
                                   return_when=asyncio.FIRST_COMPLETED)
        finally:
            loop.remove_reader(fd)
            event.cancel()
            cancelled.cancel()
            try:
                self.clear()
            finally:
                await asyncio.gather(event,return_exceptions=True)

    def pause(self):
        self.read("Press Enter to return")

    def show(self, title, lines, *, cancel=False):
        """Paginate only the display; preserve all returned evidence."""
        content = []
        for item in lines:
            line, role = item if isinstance(item, tuple) else (item, None)
            content.extend((part, role) for part in wrap(line, self.width))
        if not content:
            content = [("No records returned.", "muted")]
        heading = "Telyx | " + title
        if self.fullscreen and self.height(heading) + 4 > self.size().lines:
            content = [(line, "title") for line in wrap(heading, self.width)] + content
            heading = "Details"
        index = 0
        while index < len(content):
            self.clear()
            self.line(heading, "title")
            compact = self.fullscreen and (self.size().lines <= 14 or self.width <= 42)
            if not compact:
                self.line("-" * min(self.width, 72), "muted")
            more = f"More ({len(content)}/{len(content)}) Enter/0" if compact else f"More ({len(content)}/{len(content)} lines). Enter to continue; 0 to return"
            last = "Enter: continue | 0: cancel" if cancel else "Press Enter to return"
            reserve = max(len(list(wrap(more, self.width))), len(list(wrap(last, self.width)))) + 1
            capacity = max(1, self.size().lines - self.lines_written - reserve) if self.fullscreen else len(content)
            for line, role in content[index:index+capacity]:
                self.line(line, role)
            index += capacity
            if index < len(content):
                if self.read(f"More ({index}/{len(content)}) Enter/0" if compact else f"More ({index}/{len(content)} lines). Enter to continue; 0 to return") == "0":
                    return False
            elif cancel:
                if self.read("Enter: continue | 0: cancel") == "0":
                    return False
            else:
                self.pause()
        return True
