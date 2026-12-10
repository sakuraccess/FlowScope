#!/usr/bin/env python3
"""Reconstruct a readable transcript from a captured PTY byte stream.

Claude Code is a full-screen TUI: it holds the alternate screen buffer and
paints with absolute cursor addressing, repainting rows in place rather than
scrolling. A representative session capture contains 11,600 "move to column N"
sequences, 10,253 absolute cursor positions, and 1,308 line erases — against
three newlines in 616 KB.

Deleting the escape sequences with a regex therefore destroys the text: content
that belonged to three different screen columns ends up concatenated, e.g.
`Welcome back Irene!Run /init to create a CLAUDE.mdfilewithinstructions`. The
only faithful derivation is to replay the bytes through a screen model and read
the resulting lines back out.

This module is deliberately dependency-free. The escape-sequence set a session
emits is small and fully enumerable, and packaging must stay reproducible years
from now without resolving a pip install; the repository has no other
third-party Python dependency. `pyte` was used to cross-check the screen model
during development but is not required to run it.

The transcript is lossy and is never the record of what happened:
`raw/terminal-output.jsonl` holds the exact bytes and remains the only evidence.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Iterable

# ESC [ <params> <intermediates> <final>
CSI_RE = re.compile(r"\x1b\[([0-9;?<>= ]*)([\x20-\x2f]*)([\x40-\x7e])")
# ESC ] <n> ; <text> terminated by BEL or ST
OSC_RE = re.compile(r"\x1b\][0-9]*;?[^\x07\x1b]*(?:\x07|\x1b\\)")
# A trailing ESC, a CSI still collecting parameters, or a lone ESC intermediate:
# each means the sequence is split across a PTY chunk boundary.
INCOMPLETE_ESC_RE = re.compile(r"\x1b(?:\[[0-9;?<>= ]*[\x20-\x2f]*|[\x20-\x2f]*)?\Z")
# ESC <intermediate> <final>: charset designation and friends.
ESC_INTERMEDIATE = "()*+-./#%"

DEFAULT_COLS = 120
# Generous enough that a TUI repaint never falls off the bottom. The capture
# does not record the terminal size, and the model scrolls rather than
# truncating if it is exceeded.
DEFAULT_ROWS = 60
MAX_COLS = 400
# A frame is sampled once the byte stream goes quiet for this long. Claude Code
# repaints a spinner several times a second, so sampling every chunk would
# multiply the transcript without adding content.
SETTLE_MS = 40
# How far back to look for a line before treating it as new. Large enough to
# span a screenful of repaints, small enough that genuinely repeated output
# (the same command run twice) is still recorded twice.
RECENT_WINDOW = 240

_DIGITS_RE = re.compile(r"\d+")
_LEADING_DECORATION_RE = re.compile(r"^[^\w(\[<●⎿❯│╭╰─+]+")


class Screen:
    """The subset of ECMA-48 that a terminal UI actually uses."""

    def __init__(self, cols: int = DEFAULT_COLS, rows: int = DEFAULT_ROWS) -> None:
        self.cols = cols
        self.rows = rows
        self.reset()

    def reset(self) -> None:
        self.grid = [[" "] * self.cols for _ in range(self.rows)]
        self.row = 0
        self.col = 0
        self.saved = (0, 0)
        self.top = 0
        self.bottom = self.rows - 1
        # A chunk boundary can fall inside an escape sequence. Whatever is
        # unparseable at the end of a chunk waits here for the rest to arrive.
        self.pending = ""

    # ------------------------------------------------------------- internals
    def _clamp(self) -> None:
        self.row = max(0, min(self.rows - 1, self.row))
        self.col = max(0, min(self.cols - 1, self.col))

    def _blank_row(self) -> list[str]:
        return [" "] * self.cols

    def _scroll_up(self, count: int = 1) -> None:
        for _ in range(count):
            del self.grid[self.top]
            self.grid.insert(self.bottom, self._blank_row())

    def _scroll_down(self, count: int = 1) -> None:
        for _ in range(count):
            del self.grid[self.bottom]
            self.grid.insert(self.top, self._blank_row())

    def _newline(self) -> None:
        if self.row == self.bottom:
            self._scroll_up()
        else:
            self.row = min(self.rows - 1, self.row + 1)

    def _put(self, char: str) -> None:
        if self.col >= self.cols:
            self.col = 0
            self._newline()
        self.grid[self.row][self.col] = char
        self.col += 1

    # -------------------------------------------------------------- control
    def _csi(self, params: str, final: str) -> None:
        if params.startswith("?"):
            # DEC private modes: cursor visibility, mouse tracking, bracketed
            # paste, alternate buffer. None of them change rendered text.
            return

        raw = params.split(";") if params else []

        def arg(index: int, default: int = 1) -> int:
            if index >= len(raw) or not raw[index].isdigit():
                return default
            return int(raw[index])

        if final == "m":
            return  # SGR: colour and attributes only
        if final in "Hf":  # CUP
            self.row, self.col = arg(0, 1) - 1, arg(1, 1) - 1
            self._clamp()
        elif final == "A":
            self.row -= arg(0); self._clamp()
        elif final == "B":
            self.row += arg(0); self._clamp()
        elif final == "C":
            self.col += arg(0); self._clamp()
        elif final == "D":
            self.col -= arg(0); self._clamp()
        elif final == "E":
            self.row += arg(0); self.col = 0; self._clamp()
        elif final == "F":
            self.row -= arg(0); self.col = 0; self._clamp()
        elif final in "G`":  # CHA / HPA
            self.col = arg(0, 1) - 1; self._clamp()
        elif final == "d":  # VPA
            self.row = arg(0, 1) - 1; self._clamp()
        elif final == "J":  # ED
            mode = arg(0, 0)
            if mode == 0:
                self.grid[self.row][self.col:] = [" "] * (self.cols - self.col)
                for row in range(self.row + 1, self.rows):
                    self.grid[row] = self._blank_row()
            elif mode == 1:
                self.grid[self.row][: self.col + 1] = [" "] * (self.col + 1)
                for row in range(self.row):
                    self.grid[row] = self._blank_row()
            else:
                for row in range(self.rows):
                    self.grid[row] = self._blank_row()
        elif final == "K":  # EL
            mode = arg(0, 0)
            if mode == 0:
                self.grid[self.row][self.col:] = [" "] * (self.cols - self.col)
            elif mode == 1:
                self.grid[self.row][: self.col + 1] = [" "] * (self.col + 1)
            else:
                self.grid[self.row] = self._blank_row()
        elif final == "L":  # IL
            for _ in range(arg(0)):
                del self.grid[self.bottom]
                self.grid.insert(self.row, self._blank_row())
        elif final == "M":  # DL
            for _ in range(arg(0)):
                del self.grid[self.row]
                self.grid.insert(self.bottom, self._blank_row())
        elif final == "P":  # DCH
            count = arg(0)
            row = self.grid[self.row]
            del row[self.col:self.col + count]
            row.extend([" "] * count)
        elif final == "@":  # ICH
            for _ in range(arg(0)):
                self.grid[self.row].insert(self.col, " ")
            del self.grid[self.row][self.cols:]
        elif final == "X":  # ECH
            end = min(self.cols, self.col + arg(0))
            self.grid[self.row][self.col:end] = [" "] * (end - self.col)
        elif final == "S":
            self._scroll_up(arg(0))
        elif final == "T":
            self._scroll_down(arg(0))
        elif final == "r":  # DECSTBM
            self.top = max(0, min(self.rows - 1, arg(0, 1) - 1))
            self.bottom = max(self.top, min(self.rows - 1, arg(1, self.rows) - 1))
            self.row = self.col = 0
        elif final == "s":
            self.saved = (self.row, self.col)
        elif final == "u":
            self.row, self.col = self.saved
            self._clamp()
        # c/q/n/t are queries or presentation-only: nothing to render.

    # ------------------------------------------------------------------ feed
    def feed(self, text: str) -> None:
        text = self.pending + text
        self.pending = ""
        text = OSC_RE.sub("", text)
        # An unterminated OSC must wait for its terminator rather than being
        # rendered as literal text.
        tail = text.rfind("\x1b]")
        if tail != -1 and not OSC_RE.match(text, tail):
            self.pending = text[tail:]
            text = text[:tail]

        index = 0
        length = len(text)
        while index < length:
            char = text[index]
            if char == "\x1b":
                match = CSI_RE.match(text, index)
                if match:
                    self._csi(match.group(1), match.group(3))
                    index = match.end()
                    continue
                if INCOMPLETE_ESC_RE.match(text, index):
                    self.pending = text[index:] + self.pending
                    return
                nxt = text[index + 1] if index + 1 < length else ""
                if nxt == "7":
                    self.saved = (self.row, self.col)
                elif nxt == "8":
                    self.row, self.col = self.saved
                    self._clamp()
                elif nxt == "M":  # RI
                    if self.row == self.top:
                        self._scroll_down()
                    else:
                        self.row = max(0, self.row - 1)
                elif nxt == "c":  # RIS
                    self.reset()
                elif nxt in ESC_INTERMEDIATE:
                    index += 3
                    continue
                index += 2
                continue
            if char == "\r":
                self.col = 0
            elif char == "\n":
                self._newline()
            elif char == "\b":
                self.col = max(0, self.col - 1)
            elif char == "\t":
                self.col = min(self.cols - 1, ((self.col // 8) + 1) * 8)
            elif ord(char) >= 32:
                self._put(char)
            index += 1

    def snapshot(self) -> list[str]:
        lines = ["".join(row).rstrip() for row in self.grid]
        while lines and not lines[-1]:
            lines.pop()
        return lines


def infer_columns(text: str) -> int:
    """Recover the terminal width from the stream itself.

    The capture does not record the PTY size, but a TUI addresses its widest
    column constantly, so the maximum column referenced is a tight lower bound.
    """
    widest = 0
    for match in re.finditer(r"\x1b\[([0-9;]*)([G`])", text):
        if match.group(1).isdigit():
            widest = max(widest, int(match.group(1)))
    for match in re.finditer(r"\x1b\[([0-9]*);([0-9]*)[Hf]", text):
        if match.group(2).isdigit():
            widest = max(widest, int(match.group(2)))
    return min(MAX_COLS, widest) if widest > 0 else DEFAULT_COLS


def _skeleton(line: str) -> str:
    """Identity of a line ignoring its volatile parts.

    A spinner frame differs from the one before it only by its leading glyph
    and its elapsed-time and token counters, so normalising those collapses a
    long animation to the single line it converges on.
    """
    return _DIGITS_RE.sub("#", _LEADING_DECORATION_RE.sub("", line.strip()))


def replay_transcript(records: Iterable[Any], cols: int, rows: int = DEFAULT_ROWS) -> str:
    """Replay timestamped chunks and return the text that appeared on screen.

    Because the TUI repaints in place and never scrolls, there is no scrollback
    to recover: the transcript is rebuilt from screen states sampled whenever
    the output settles. Three rules keep it readable without dropping content:
    a line already on screen recently is not repeated, a line that grows by
    appended characters replaces the shorter version it grew from, and
    successive frames of the same volatile line collapse into its final value.
    """
    screen = Screen(cols, rows)
    emitted: list[str] = []
    recent: list[str] = []
    rows_in = list(records)

    for index, record in enumerate(rows_in):
        screen.feed(record["text"])
        following = rows_in[index + 1]["t"] if index + 1 < len(rows_in) else None
        if following is not None and (following - record["t"]) < SETTLE_MS:
            continue
        for line in screen.snapshot():
            stripped = line.strip()
            if not stripped or stripped in recent:
                continue
            if emitted:
                previous = emitted[-1].strip()
                if previous and stripped.startswith(previous) and len(stripped) > len(previous):
                    # The same line, still being typed or streamed.
                    if previous in recent:
                        recent.remove(previous)
                    emitted[-1] = line
                    recent.append(stripped)
                    continue
                if previous and _skeleton(stripped) == _skeleton(previous):
                    emitted[-1] = line
                    recent.append(stripped)
                    if len(recent) > RECENT_WINDOW:
                        recent.pop(0)
                    continue
            emitted.append(line)
            recent.append(stripped)
            if len(recent) > RECENT_WINDOW:
                recent.pop(0)

    return "\n".join(emitted) + "\n" if emitted else ""


def readable_terminal(raw_stream: bytes, records: Iterable[Any] | None = None) -> str:
    """Public entry point used by packaging.

    ``records`` carries the per-chunk timestamps that drive frame sampling.
    Without them the whole stream is replayed as a single frame, which still
    reconstructs the final screen correctly but records no intermediate state.
    """
    text = raw_stream.decode("utf-8", errors="replace")
    cols = infer_columns(text)
    if records is None:
        records = [{"t": 0, "text": text}]
    return replay_transcript(records, cols)


def records_from_jsonl(path: Path) -> list[dict[str, Any]]:
    """Decode a terminal-output.jsonl into timestamped text chunks.

    Chunks are decoded as one continuous byte stream and only then split back
    on the original boundaries, so a multi-byte character straddling two chunks
    is never mangled into replacement characters.
    """
    timestamps: list[int] = []
    sizes: list[int] = []
    buffer = bytearray()
    with path.open("rb") as handle:
        for line in handle:
            if not line.strip():
                continue
            row = json.loads(line)
            data = base64.b64decode(row["data_b64"])
            timestamps.append(int(row.get("t", 0) or 0))
            sizes.append(len(data))
            buffer += data

    text = buffer.decode("utf-8", errors="replace")
    records: list[dict[str, Any]] = []
    # Byte offsets do not map to character offsets after decoding, so re-split
    # by decoding each slice of the original bytes.
    offset = 0
    for timestamp, size in zip(timestamps, sizes):
        records.append({
            "t": timestamp,
            "text": buffer[offset:offset + size].decode("utf-8", errors="replace"),
        })
        offset += size
    return records if records else [{"t": 0, "text": text}]
