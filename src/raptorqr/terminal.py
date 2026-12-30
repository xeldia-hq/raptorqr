"""Flicker-free terminal QR rendering and playback.

The renderer mirrors ``@raptorqr/cli/src/terminal_raster.ts``: two QR module
rows per terminal line using Unicode half blocks, a 4-module quiet zone and
explicit ANSI colours.  Playback uses the alternate screen buffer, a hidden
cursor and one cursor-home write per frame instead of incremental redraws.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Protocol, TextIO

BLOCK_FULL = "\u2588"
BLOCK_UPPER = "\u2580"
BLOCK_LOWER = "\u2584"
BLOCK_EMPTY = " "

ENTER_ALT_SCREEN = "\x1b[?1049h"
EXIT_ALT_SCREEN = "\x1b[?1049l"
HIDE_CURSOR = "\x1b[?25l"
SHOW_CURSOR = "\x1b[?25h"
CURSOR_HOME = "\x1b[H"
CLEAR_SCREEN = "\x1b[2J\x1b[H"
ERASE_TO_EOL = "\x1b[K"
ERASE_TO_EOS = "\x1b[J"
RESET = "\x1b[0m"

BAR_FILL = "\u2588"
BAR_EMPTY = "\u2591"
DEFAULT_BAR_WIDTH = 16
CONTROLS_HELP = "Space pause | +/- FPS | o ord | q"

LIGHT_STYLE = "\x1b[47m\x1b[30m"  # white background, black foreground
DARK_STYLE = "\x1b[40m\x1b[37m"  # black background, white foreground

DEFAULT_QUIET_ZONE = 4
MIN_FPS = 1
MAX_FPS = 60
DEFAULT_FPS = 15
KEY_POLL_SECONDS = 0.05


def render_qr_lines(
    matrix: Sequence[Sequence[bool]],
    quiet_zone: int = DEFAULT_QUIET_ZONE,
    invert: bool = False,
) -> list[str]:
    """Render a QR module matrix to terminal lines (two module rows per line)."""
    size = len(matrix)
    if size == 0 or any(len(row) != size for row in matrix):
        raise ValueError("QR matrix must be a non-empty square")
    if quiet_zone < 0:
        raise ValueError(f"Quiet zone must be >= 0, got {quiet_zone}")

    style = DARK_STYLE if invert else LIGHT_STYLE
    total_width = size + quiet_zone * 2
    pad_rows = (quiet_zone + 1) // 2
    lines = [style + " " * total_width + RESET for _ in range(pad_rows)]

    for y in range(0, size, 2):
        chars: list[str] = [" "] * quiet_zone
        for x in range(size):
            top = bool(matrix[y][x])
            bottom = y + 1 < size and bool(matrix[y + 1][x])
            if top and bottom:
                chars.append(BLOCK_FULL)
            elif top:
                chars.append(BLOCK_UPPER)
            elif bottom:
                chars.append(BLOCK_LOWER)
            else:
                chars.append(BLOCK_EMPTY)
        chars.extend([" "] * quiet_zone)
        lines.append(style + "".join(chars) + RESET)

    lines.extend(style + " " * total_width + RESET for _ in range(pad_rows))
    return lines


def module_count_for_version(version: int) -> int:
    """QR modules per side for a version (4V + 17)."""
    return 4 * version + 17


def required_viewport(
    version: int,
    quiet_zone: int = DEFAULT_QUIET_ZONE,
    status_bar: bool = True,
) -> tuple[int, int]:
    """Terminal (columns, lines) needed to display a QR version flicker-free."""
    size = module_count_for_version(version)
    columns = size + quiet_zone * 2
    rows = (size + 1) // 2 + 2 * ((quiet_zone + 1) // 2)
    return columns, rows + (1 if status_bar else 0)


def fits_viewport(
    version: int,
    columns: int,
    lines: int,
    quiet_zone: int = DEFAULT_QUIET_ZONE,
    status_bar: bool = True,
) -> bool:
    """Whether ``version`` fits in the given terminal viewport."""
    need_columns, need_lines = required_viewport(version, quiet_zone, status_bar)
    return columns >= need_columns and lines >= need_lines


def largest_fitting_version(
    requested: int,
    columns: int,
    lines: int,
    quiet_zone: int = DEFAULT_QUIET_ZONE,
    status_bar: bool = True,
) -> int | None:
    """Largest version <= ``requested`` that fits the viewport, if any."""
    for version in range(requested, 0, -1):
        if fits_viewport(version, columns, lines, quiet_zone, status_bar):
            return version
    return None


def format_bytes(size: int) -> str:
    """Compact human-readable byte count."""
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def truncate_line(text: str, width: int) -> str:
    """Truncate a status line to ``width`` columns with an ellipsis."""
    if width <= 0:
        return ""
    if len(text) <= width:
        return text
    if width == 1:
        return "\u2026"
    return text[: width - 1] + "\u2026"


@dataclass(frozen=True)
class PlayerState:
    """State exposed to the status-line builder."""

    frame_index: int
    frame_count: int
    fps: int
    paused: bool
    loop: int = 0
    pass_index: int | None = None
    pass_count: int | None = None


def format_progress_bar(current: int, total: int, width: int = DEFAULT_BAR_WIDTH) -> str:
    """Render a fixed-width progress bar with percentage."""
    ratio = 0.0 if total <= 0 else min(1.0, max(0.0, current / total))
    bar_width = max(1, width)
    filled = round(ratio * bar_width)
    percent = round(ratio * 100)
    return f"[{BAR_FILL * filled}{BAR_EMPTY * (bar_width - filled)}] {percent:3d}%"


def format_status(
    state: PlayerState,
    *,
    filename: str,
    size: int,
    compressed: bool,
    strategy: str,
    width: int | None = None,
) -> str:
    """Build the compact one-line status bar."""
    parts = []
    if state.paused:
        parts.append("PAUSED")
    parts.extend(
        [
            filename,
            format_bytes(size),
            "compressed" if compressed else "raw",
            f"{state.fps} FPS",
            f"frame {state.frame_index + 1}/{state.frame_count}",
            strategy,
        ]
    )
    line = " \u00b7 ".join(parts)
    return truncate_line(line, width) if width is not None else line


def format_footer(
    state: PlayerState,
    *,
    filename: str,
    size: int,
    compressed: bool,
    strategy: str,
    version: int | None = None,
    ecc: str | None = None,
    mime_type: str | None = None,
    invert: bool = False,
    width: int | None = None,
    max_lines: int = 3,
) -> str:
    """Build a multi-line footer with status, progress, active settings and help."""
    # Keep a 1-column margin on terminals so the final character never auto-wraps
    # and pushes the bottom footer line off-screen.
    safe_width = max(1, width - 1) if width is not None else None
    if max_lines <= 1:
        return format_status(
            state,
            filename=filename,
            size=size,
            compressed=compressed,
            strategy=strategy,
            width=safe_width,
        )

    status_label = "PAUSED " if state.paused else "PLAYING"
    pass_idx = state.pass_index if state.pass_index is not None else state.frame_index
    pass_cnt = state.pass_count if state.pass_count is not None else state.frame_count
    cycle = f"loop {state.loop}" if state.loop > 0 else "init"
    if safe_width is not None and safe_width < 52:
        status_parts = [
            status_label.strip(),
            f"f{pass_idx + 1}/{pass_cnt}",
            cycle,
            f"{state.fps} FPS",
        ]
    else:
        bar_width = 10 if (safe_width is not None and safe_width < 70) else DEFAULT_BAR_WIDTH
        bar = format_progress_bar(pass_idx + 1, pass_cnt, width=bar_width)
        status_parts = [
            f"{status_label} {bar}",
            f"frame {pass_idx + 1}/{pass_cnt}",
            cycle,
            f"{state.fps} FPS",
        ]
    if max_lines == 2:
        status_parts.append(strategy)
    status_line = " \u00b7 ".join(status_parts)

    info_parts = [filename, format_bytes(size)]
    if mime_type:
        info_parts.append(mime_type)
    info_parts.append("compressed" if compressed else "raw")
    if version is not None and ecc is not None:
        info_parts.append(f"V{version}-{ecc}")
    elif version is not None:
        info_parts.append(f"V{version}")
    info_parts.append(strategy)
    if invert:
        info_parts.append("inverted")
    info_line = " \u00b7 ".join(info_parts)
    if safe_width is not None and len(info_line) > safe_width and mime_type:
        info_parts.remove(mime_type)
        info_line = " \u00b7 ".join(info_parts)
    if safe_width is not None and len(info_line) > safe_width:
        tail = " \u00b7 ".join(info_parts[1:])
        avail = safe_width - len(tail) - 3
        if avail >= 4:
            info_parts[0] = truncate_line(filename, avail)
            info_line = " \u00b7 ".join(info_parts)
        else:
            info_line = tail

    lines = (
        [status_line, CONTROLS_HELP] if max_lines == 2 else [status_line, info_line, CONTROLS_HELP]
    )
    if safe_width is not None:
        lines = [truncate_line(line, safe_width) for line in lines]
    return "\n".join(lines)


class KeySource(Protocol):
    """Non-blocking single-key reader used by the player."""

    def read(self, timeout: float) -> str | None:
        """Return one key or ``None`` when the timeout expires."""
        ...

    def close(self) -> None:
        """Restore terminal state."""
        ...


class IteratorKeySource:
    """Deterministic key source for tests."""

    def __init__(self, keys: Iterable[str]) -> None:
        self._keys: Iterator[str] = iter(keys)

    def read(self, timeout: float) -> str | None:
        del timeout
        return next(self._keys, None)

    def close(self) -> None:
        return


class NullKeySource:
    """Key source used when no terminal is available."""

    def read(self, timeout: float) -> str | None:
        time.sleep(min(max(timeout, 0.0), KEY_POLL_SECONDS))
        return None

    def close(self) -> None:
        return


class TtyKeySource:
    """Read keys from ``/dev/tty`` (or stdin) in cbreak mode."""

    def __init__(self) -> None:
        self._fd: int | None = None
        self._owned = False
        self._saved: list[int | list[bytes | int]] | None = None
        if sys.platform == "win32":
            return
        if os.name != "posix":
            return
        try:
            import termios
            import tty
        except ImportError:  # pragma: no cover - non-POSIX
            return

        try:
            self._fd = os.open("/dev/tty", os.O_RDONLY | os.O_NONBLOCK)
            self._owned = True
        except OSError:
            if sys.stdin.isatty():
                self._fd = sys.stdin.fileno()
        if self._fd is None:
            return
        try:
            self._saved = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        except termios.error:  # pragma: no cover - unusual tty
            self._saved = None
            if self._owned:
                os.close(self._fd)
            self._fd = None
            self._owned = False

    def read(self, timeout: float) -> str | None:
        if self._fd is None:
            time.sleep(min(max(timeout, 0.0), KEY_POLL_SECONDS))
            return None
        import select

        ready, _, _ = select.select([self._fd], [], [], max(timeout, 0.0))
        if not ready:
            return None
        try:
            data = os.read(self._fd, 1)
        except (BlockingIOError, OSError):
            return None
        if not data:
            return None
        return data.decode("utf-8", "replace")

    def close(self) -> None:
        if self._fd is None:
            return
        if self._saved is not None and sys.platform != "win32":
            import termios

            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)
        if self._owned:
            os.close(self._fd)
        self._fd = None


class alternate_screen:  # noqa: N801 - context-manager style name
    """Context manager switching to the alternate screen and hiding the cursor."""

    def __init__(self, output: TextIO) -> None:
        self._output = output

    def __enter__(self) -> alternate_screen:
        self._output.write(ENTER_ALT_SCREEN + CLEAR_SCREEN + HIDE_CURSOR)
        self._output.flush()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self._output.write(SHOW_CURSOR + EXIT_ALT_SCREEN)
        self._output.flush()


class TerminalPlayer:
    """Flicker-free QR playback loop with keyboard controls."""

    def __init__(
        self,
        frame_lines: Callable[[int], Sequence[str]],
        frame_count: int,
        status: Callable[[PlayerState], str],
        *,
        fps: int = DEFAULT_FPS,
        output: TextIO | None = None,
        keys: KeySource | None = None,
        clock: Callable[[], float] = time.monotonic,
        loop_start: int = 0,
        on_key: Callable[[str], bool] | None = None,
    ) -> None:
        if frame_count <= 0:
            raise ValueError("frame_count must be positive")
        if not 0 <= loop_start < frame_count:
            raise ValueError(f"loop_start must be in 0..{frame_count - 1}, got {loop_start}")
        self._frame_lines = frame_lines
        self._frame_count = frame_count
        self._loop_start = loop_start
        self._status = status
        self._fps = clamp_fps(fps)
        self._output = output if output is not None else sys.stdout
        self._keys = keys if keys is not None else NullKeySource()
        self._clock = clock
        self._on_key = on_key
        self._pending_reset = False
        self._pending_refresh = False
        self._pending_clear = False

    def update_stream(
        self,
        frame_count: int,
        *,
        loop_start: int = 0,
        reset: bool = True,
        clear: bool = False,
    ) -> None:
        """Update stream dimensions from an ``on_key`` callback."""
        if frame_count <= 0:
            raise ValueError("frame_count must be positive")
        if not 0 <= loop_start < frame_count:
            raise ValueError(f"loop_start must be in 0..{frame_count - 1}, got {loop_start}")
        self._frame_count = frame_count
        self._loop_start = loop_start
        self._pending_refresh = True
        if reset:
            self._pending_reset = True
        if clear:
            self._pending_clear = True

    def run(self) -> None:
        """Play frames until ``q``/Ctrl-C."""
        keys = self._keys
        output = self._output
        fps = self._fps
        paused = False
        index = 0
        loop = 1 if self._loop_start == 0 else 0
        shown = 0
        current = list(self._frame_lines(0))
        dirty = True
        last_frame_time = self._clock()
        next_frame = last_frame_time

        try:
            with alternate_screen(output):
                while True:
                    now = self._clock()
                    if not paused and now >= next_frame:
                        if shown > 0:
                            if self._loop_start > 0 and index < self._loop_start:
                                index += 1
                                if index == self._loop_start:
                                    loop = 1
                            else:
                                span = self._frame_count - self._loop_start
                                next_index = (
                                    self._loop_start + (index - self._loop_start + 1) % span
                                )
                                if next_index == self._loop_start:
                                    loop += 1
                                index = next_index
                            current = list(self._frame_lines(index))
                        shown += 1
                        dirty = True
                        last_frame_time = now
                        next_frame = now + 1.0 / fps

                    if dirty:
                        if self._loop_start > 0 and index < self._loop_start:
                            pass_index = index
                            pass_count = self._loop_start
                        else:
                            pass_index = index - self._loop_start
                            pass_count = self._frame_count - self._loop_start
                        state = PlayerState(
                            frame_index=index,
                            frame_count=self._frame_count,
                            fps=fps,
                            paused=paused,
                            loop=loop,
                            pass_index=pass_index,
                            pass_count=pass_count,
                        )
                        status_lines = [
                            f"{line}{ERASE_TO_EOL}" for line in self._status(state).split("\n")
                        ]
                        prefix = CLEAR_SCREEN if self._pending_clear else CURSOR_HOME
                        self._pending_clear = False
                        output.write(prefix + "\n".join([*current, *status_lines]) + ERASE_TO_EOS)
                        output.flush()
                        dirty = False

                    timeout = KEY_POLL_SECONDS if paused else max(0.0, next_frame - self._clock())
                    key = keys.read(timeout)
                    if key is None:
                        continue
                    if key in ("q", "Q", "\x03"):
                        return
                    if key == " ":
                        paused = not paused
                        dirty = True
                    elif key in ("+", "="):
                        fps = clamp_fps(fps + 1)
                        next_frame = last_frame_time + 1.0 / fps
                        dirty = True
                    elif key in ("-", "_"):
                        fps = clamp_fps(fps - 1)
                        next_frame = last_frame_time + 1.0 / fps
                        dirty = True
                    elif self._on_key is not None and self._on_key(key):
                        if self._pending_reset:
                            index = 0
                            loop = 1 if self._loop_start == 0 else 0
                            shown = 0
                            last_frame_time = self._clock()
                            next_frame = last_frame_time
                            self._pending_reset = False
                        if self._pending_refresh:
                            if index >= self._frame_count:
                                index = 0
                            current = list(self._frame_lines(index))
                            self._pending_refresh = False
                        dirty = True
        finally:
            keys.close()


def clamp_fps(fps: int) -> int:
    """Clamp a frame rate to the supported range."""
    return min(MAX_FPS, max(MIN_FPS, int(fps)))
