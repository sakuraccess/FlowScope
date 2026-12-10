"""Tests for the terminal screen replay used to derive a readable transcript."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ANALYSIS_DIR = Path(__file__).resolve().parents[1]
if str(ANALYSIS_DIR) not in sys.path:
    sys.path.insert(0, str(ANALYSIS_DIR))

import vt_replay  # noqa: E402


def render(text: str, cols: int = 40, rows: int = 6) -> list[str]:
    screen = vt_replay.Screen(cols, rows)
    screen.feed(text)
    return screen.snapshot()


class ScreenModelTests(unittest.TestCase):
    def test_absolute_column_addressing_keeps_columns_apart(self):
        # The failure the replay exists to fix: stripping these sequences
        # concatenates text belonging to three different screen columns.
        self.assertEqual(
            render("\x1b[1;1Hleft\x1b[1;20Hright"),
            ["left" + " " * 15 + "right"],
        )

    def test_carriage_return_overwrites_in_place(self):
        # CR returns to column 0 without erasing, so the tail of the previous
        # write survives. This is why a naive strip produces run-together text.
        self.assertEqual(render("loading...\rdone"), ["doneing..."])

    def test_erase_in_line_clears_to_the_right(self):
        self.assertEqual(render("stale text\r\x1b[Knew"), ["new"])

    def test_cursor_addressing_paints_rows_out_of_order(self):
        self.assertEqual(render("\x1b[3;1Hthird\x1b[1;1Hfirst"), ["first", "", "third"])

    def test_scroll_region_scrolls_instead_of_overflowing(self):
        screen = vt_replay.Screen(20, 3)
        screen.feed("one\r\ntwo\r\nthree\r\nfour")
        self.assertEqual(screen.snapshot(), ["two", "three", "four"])

    def test_utf8_and_box_drawing_survive(self):
        self.assertEqual(render("╭───╮ 🙂"), ["╭───╮ 🙂"])

    def test_sgr_colour_is_not_rendered_as_text(self):
        self.assertEqual(render("\x1b[38;2;215;119;87mred\x1b[39m"), ["red"])

    def test_osc_title_is_not_rendered_as_text(self):
        self.assertEqual(render("\x1b]0;window title\x07visible"), ["visible"])


class ChunkBoundaryTests(unittest.TestCase):
    """A PTY delivers arbitrary byte slices, not whole escape sequences."""

    SEQUENCE = (
        "\x1b[H\x1b[38;2;215;119;87mHELLO\x1b[39m"
        "\x1b[2;5Hworld\x1b[K\x1b]0;title\x07!"
    )

    def test_every_split_point_produces_the_same_screen(self):
        expected = render(self.SEQUENCE)
        for cut in range(1, len(self.SEQUENCE)):
            screen = vt_replay.Screen(40, 6)
            screen.feed(self.SEQUENCE[:cut])
            screen.feed(self.SEQUENCE[cut:])
            self.assertEqual(
                screen.snapshot(), expected, f"split at {cut} changed the screen"
            )

    def test_byte_at_a_time_matches_whole_stream(self):
        screen = vt_replay.Screen(40, 6)
        for character in self.SEQUENCE:
            screen.feed(character)
        self.assertEqual(screen.snapshot(), render(self.SEQUENCE))


class TranscriptTests(unittest.TestCase):
    def test_plain_output_round_trips(self):
        derived = vt_replay.readable_terminal(
            b"\x1b[31mhello\x1b[0m\r\n" + b"world\n"
        )
        self.assertEqual(derived, "hello\nworld\n")

    def test_empty_capture_yields_empty_transcript(self):
        self.assertEqual(vt_replay.readable_terminal(b""), "")

    def test_a_repainted_spinner_collapses_to_its_final_frame(self):
        # Claude Code repaints a status line several times a second. Without
        # collapsing, the animation would dominate the transcript.
        records = [
            {"t": index * 100, "text": f"\x1b[1;1H\x1b[K* Working… ({index}s · ↓ {index * 7} tokens)"}
            for index in range(1, 12)
        ]
        text = vt_replay.replay_transcript(records, cols=60)
        self.assertEqual(len(text.strip().splitlines()), 1)
        self.assertIn("11s", text)

    def test_a_line_being_typed_is_recorded_once_at_full_length(self):
        typed = "what is the current state of the repo?"
        records = [
            {"t": index * 100, "text": f"\x1b[1;1H\x1b[K❯ {typed[:index]}"}
            for index in range(1, len(typed) + 1)
        ]
        text = vt_replay.replay_transcript(records, cols=80)
        self.assertEqual(text.strip(), f"❯ {typed}")

    def test_infer_columns_reads_the_widest_addressed_column(self):
        self.assertEqual(vt_replay.infer_columns("\x1b[80G\x1b[208Gx"), 208)
        self.assertEqual(vt_replay.infer_columns("no addressing"), vt_replay.DEFAULT_COLS)


if __name__ == "__main__":
    unittest.main()
