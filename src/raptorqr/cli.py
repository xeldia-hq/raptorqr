"""``raptorqr`` command line interface.

Encodes a file or stdin into a looping animated QR stream and plays it in the
terminal, or exports the stream as an animated GIF.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import time
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .autotune import AUTO_MAX_QR_VERSION, choose_fps, choose_order, choose_qr_version
from .fec import DEFAULT_RAPTORQ_REPAIR_PERCENT, FECError
from .preprocess import preprocess_payload
from .protocol import PacketizeResult, packetize
from .qr import (
    ECC_LEVELS,
    MAX_QR_VERSION,
    MIN_QR_VERSION,
    QRError,
    encode_qr_matrix,
    max_byte_capacity,
    module_count,
    normalize_version,
)
from .scheduler import (
    PlaybackOrders,
    PlaybackStrategy,
    create_playback_orders,
    normalize_playback_strategy,
)
from .terminal import (
    MAX_FPS,
    MIN_FPS,
    PlayerState,
    TerminalPlayer,
    TtyKeySource,
    format_footer,
    largest_fitting_version,
    render_qr_lines,
    required_viewport,
)

MIME_TYPES = {
    ".txt": "text/plain",
    ".html": "text/html",
    ".css": "text/css",
    ".js": "application/javascript",
    ".ts": "application/typescript",
    ".json": "application/json",
    ".xml": "application/xml",
    ".csv": "text/csv",
    ".md": "text/markdown",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".zip": "application/zip",
    ".gz": "application/gzip",
    ".tar": "application/x-tar",
    ".mp3": "audio/mpeg",
    ".mp4": "video/mp4",
    ".wasm": "application/wasm",
    ".bin": "application/octet-stream",
}
DEFAULT_MIME_TYPE = "application/octet-stream"
DEFAULT_QR_VERSION = 20
DEFAULT_ECC = "L"

CLI_ORDER_MAP: dict[str, PlaybackStrategy] = {
    "fast": "fast-start",
    "balanced": "balanced",
    "spread": "even-spread",
}
CLI_ORDER_NAMES: tuple[str, ...] = tuple(CLI_ORDER_MAP)
CLI_ORDER_LABELS: dict[PlaybackStrategy, str] = {
    strategy: name for name, strategy in CLI_ORDER_MAP.items()
}
DEFAULT_ORDER = "fast"
DEFAULT_STRATEGY: PlaybackStrategy = CLI_ORDER_MAP[DEFAULT_ORDER]

#: How long a transient live-tweak notice stays visible in the footer.
NOTICE_DURATION_SECONDS = 2.5

#: QR frame cache size during terminal playback.
FRAME_CACHE_SIZE = 64


class CliError(RuntimeError):
    """User-facing command line error."""


def mime_from_path(path: str) -> str:
    """MIME type from the upstream extension table."""
    suffix = Path(path).suffix.lower()
    return MIME_TYPES.get(suffix, DEFAULT_MIME_TYPE)


def build_parser() -> argparse.ArgumentParser:
    """Create the argument parser."""
    parser = argparse.ArgumentParser(
        prog="raptorqr",
        description=(
            "Encode text or a file into a looping animated QR stream and play it "
            "in the terminal (or export a GIF). With no FILE, reads from stdin; "
            "press Ctrl-D (EOF) to finish input."
        ),
        epilog=(
            "Controls during playback: Space pause/resume, +/- FPS, ,/. (< / >) QR ±1, "
            "[/] QR ±5, e ECC, o order, r raw/compress, i invert, q/Ctrl-C quit. "
            "Use 'raptorqr decode INPUT' (requires raptorqr[decode]) to reconstruct "
            "a transfer from a GIF, image, or directory of QR images."
        ),
    )
    parser.add_argument(
        "input",
        nargs="?",
        default="-",
        metavar="FILE",
        help="file to send, or '-'/omitted to read stdin (press Ctrl-D to finish)",
    )
    parser.add_argument(
        "-f",
        "--fps",
        type=int,
        default=None,
        metavar="N",
        help=f"playback speed in frames per second, {MIN_FPS}-{MAX_FPS} (default: auto)",
    )
    parser.add_argument(
        "-q",
        "--qr-version",
        type=int,
        default=None,
        metavar="V",
        help=(
            f"QR density/version {MIN_QR_VERSION}-{MAX_QR_VERSION}; "
            "auto-fits terminal (default: auto)"
        ),
    )
    parser.add_argument(
        "-e",
        "--ecc",
        type=str.upper,
        choices=list(ECC_LEVELS),
        default=DEFAULT_ECC,
        help=f"QR error correction: L (fastest) to H (most resilient) (default: {DEFAULT_ECC})",
    )
    parser.add_argument(
        "-o",
        "--order",
        choices=list(CLI_ORDER_NAMES),
        default=None,
        help="frame order: fast (source-first), balanced, or spread (interleaved) (default: auto)",
    )
    parser.add_argument(
        "-r",
        "--raw",
        action="store_true",
        help="send raw bytes without DEFLATE compression",
    )
    parser.add_argument(
        "-i",
        "--invert",
        action="store_true",
        help="render light-on-dark for light terminal themes",
    )
    parser.add_argument(
        "-n",
        "--name",
        default=None,
        metavar="NAME",
        help="override the filename metadata sent in the stream",
    )
    parser.add_argument(
        "-m",
        "--mime",
        default=None,
        metavar="TYPE",
        help=(
            "override MIME type (e.g. text/plain, application/json, "
            "application/pdf, application/octet-stream)"
        ),
    )
    parser.add_argument(
        "-g",
        "--gif",
        metavar="PATH",
        default=None,
        help="export an animated GIF instead of playing in the terminal",
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="show the raptorqr version and exit",
    )
    return parser


def read_input(
    path: str,
    filename_override: str | None,
    mime_override: str | None,
) -> tuple[bytes, bool, str | None, str | None]:
    """Read file or stdin bytes and resolve text/file semantics."""
    if path == "-":
        data = sys.stdin.buffer.read()
        is_text = filename_override is None
        filename = filename_override
        mime = mime_override or (DEFAULT_MIME_TYPE if filename else None)
    else:
        source = Path(path)
        if not source.exists():
            raise CliError(f"file not found: {path}")
        if not source.is_file():
            raise CliError(f"not a regular file: {path}")
        data = source.read_bytes()
        is_text = False
        filename = filename_override or source.name
        mime = mime_override or mime_from_path(source.name)
    return data, is_text, filename, mime


def transport_mtu(version: int, ecc: str) -> int:
    """Maximum RaptorQ transport payload for a QR profile."""
    return max_byte_capacity(version, ecc) - 12


def _terminal_size() -> tuple[int, int]:
    """Return terminal (columns, lines), matching Python 3.11+ fallback for 0x0 PTYs."""
    columns, lines = shutil.get_terminal_size()
    return columns or 80, lines or 24


def _max_terminal_version(gif: str | None) -> int:
    """Maximum QR version allowed for the current output target."""
    if gif is not None:
        return AUTO_MAX_QR_VERSION
    if not sys.stdout.isatty():
        raise CliError(
            "refusing to play a QR stream to a non-TTY output; "
            "use --gif PATH to export, or run in a terminal"
        )
    columns, lines = _terminal_size()
    fitting = largest_fitting_version(MAX_QR_VERSION, columns, lines)
    if fitting is None:
        need_columns, need_lines = required_viewport(1)
        raise CliError(
            f"terminal is too small ({columns}x{lines}); a V1 QR needs {need_columns}x{need_lines}"
        )
    return fitting


def _resolve_version(version: int, gif: str | None) -> int:
    """Clamp an explicit QR version silently to fit the terminal."""
    if gif is not None:
        return version
    return min(version, _max_terminal_version(gif))


def _frame_positions(orders: PlaybackOrders) -> tuple[int, int]:
    """Return (frame_count, loop_start) for initial-then-loop playback."""
    return len(orders.initial_order) + len(orders.loop_order), len(orders.initial_order)


def _packet_index(orders: PlaybackOrders, position: int) -> int:
    if position < len(orders.initial_order):
        return orders.initial_order[position]
    loop = orders.loop_order
    return loop[(position - len(orders.initial_order)) % len(loop)]


def export_gif(
    target: str,
    result: PacketizeResult,
    orders: PlaybackOrders,
    *,
    version: int,
    ecc: str,
    fps: int,
) -> int:
    """Write the looping playback order as an animated GIF."""
    try:
        from .gif import create_qr_gif
    except ImportError as exc:
        raise CliError(str(exc)) from exc

    order = orders.loop_order
    matrices = [encode_qr_matrix(result.frames[index], version, ecc) for index in order]
    scale = max(2, round(360 / (module_count(version) + 8)))
    create_qr_gif(
        matrices,
        target,
        delay_ms=max(1, round(1000 / fps)),
        scale=scale,
    )
    print(f"wrote {target} ({len(matrices)} frames)")
    return 0


def _cycle_order(strategy: PlaybackStrategy) -> PlaybackStrategy:
    current = CLI_ORDER_LABELS.get(strategy, DEFAULT_ORDER)
    next_name = CLI_ORDER_NAMES[(CLI_ORDER_NAMES.index(current) + 1) % len(CLI_ORDER_NAMES)]
    return CLI_ORDER_MAP[next_name]


def _next_valid_ecc(version: int, ecc: str) -> str | None:
    upper = ecc.upper()
    start = ECC_LEVELS.index(upper) if upper in ECC_LEVELS else 0
    for offset in range(1, len(ECC_LEVELS)):
        candidate = ECC_LEVELS[(start + offset) % len(ECC_LEVELS)]
        if transport_mtu(version, candidate) > 4:
            return candidate
    return None


def play(
    result: PacketizeResult,
    orders: PlaybackOrders,
    *,
    version: int,
    ecc: str,
    fps: int,
    invert: bool,
    filename: str,
    mime_type: str | None = None,
    strategy: PlaybackStrategy,
    raw_data: bytes | None = None,
    is_text: bool = False,
    metadata_filename: str | None = None,
    compress: bool = True,
) -> int:
    """Run the terminal player with live controls for tweaking playback flags."""
    active_result = result
    active_orders = orders
    active_version = version
    active_ecc = ecc
    active_invert = invert
    active_strategy = strategy
    active_compress = compress
    cache: dict[int, list[str]] = {}
    notice_text: str | None = None
    notice_until = 0.0

    def set_notice(message: str) -> None:
        nonlocal notice_text, notice_until
        notice_text = message
        notice_until = time.monotonic() + NOTICE_DURATION_SECONDS

    def clear_notice() -> None:
        nonlocal notice_text, notice_until
        notice_text = None
        notice_until = 0.0

    def packetize_for(new_version: int, new_ecc: str, new_compress: bool) -> PacketizeResult:
        if raw_data is None:
            raise ValueError("raw input data is unavailable for live re-encoding")
        mtu = transport_mtu(new_version, new_ecc)
        if mtu <= 4:
            raise CliError(f"V{new_version}-{new_ecc} is too small (MTU {mtu})")
        return packetize(
            raw_data,
            is_text=is_text,
            compress=new_compress,
            filename=metadata_filename,
            mime_type=mime_type,
            max_transport_payload_size=mtu,
            repair_percent=DEFAULT_RAPTORQ_REPAIR_PERCENT,
        )

    def frame_lines(position: int) -> Sequence[str]:
        packet_index = _packet_index(active_orders, position)
        cached = cache.get(packet_index)
        if cached is None:
            matrix = encode_qr_matrix(
                active_result.frames[packet_index], active_version, active_ecc
            )
            cached = render_qr_lines(matrix, invert=active_invert)
            if len(cache) >= FRAME_CACHE_SIZE:
                cache.pop(next(iter(cache)))
            cache[packet_index] = cached
        return cached

    columns, lines = _terminal_size()
    _, qr_rows = required_viewport(active_version, status_bar=False)
    footer_lines = min(3, max(1, lines - qr_rows))

    def refresh_viewport() -> None:
        nonlocal columns, lines, footer_lines
        columns, lines = _terminal_size()
        _, qr_rows_now = required_viewport(active_version, status_bar=False)
        footer_lines = min(3, max(1, lines - qr_rows_now))

    def status(state: PlayerState) -> str:
        # Re-read terminal dimensions on every redraw so live resizes stay scaled.
        cols_now, rows_now = _terminal_size()
        _, qr_rows_now = required_viewport(active_version, status_bar=False)
        footer_now = min(3, max(1, rows_now - qr_rows_now))
        active_notice = notice_text if (notice_text and time.monotonic() < notice_until) else None
        return format_footer(
            state,
            filename=filename,
            size=active_result.data_length,
            compressed=active_result.is_compressed,
            strategy=CLI_ORDER_LABELS.get(active_strategy, DEFAULT_ORDER),
            version=active_version,
            ecc=active_ecc,
            mime_type=mime_type,
            invert=active_invert,
            notice=active_notice,
            width=cols_now,
            max_lines=footer_now,
        )

    def handle_key(key: str) -> bool:
        nonlocal active_result, active_orders, active_version, active_ecc
        nonlocal active_invert, active_strategy, active_compress

        if key in ("i", "I"):
            active_invert = not active_invert
            cache.clear()
            clear_notice()
            frame_count, loop_start = _frame_positions(active_orders)
            player.update_stream(frame_count, loop_start=loop_start, reset=False, clear=False)
            return True

        if key in ("o", "O"):
            active_strategy = _cycle_order(active_strategy)
            active_orders = create_playback_orders(
                active_result.source_packet_indices,
                active_result.repair_packet_indices,
                active_strategy,
            )
            cache.clear()
            clear_notice()
            frame_count, loop_start = _frame_positions(active_orders)
            player.update_stream(frame_count, loop_start=loop_start, reset=True, clear=False)
            return True

        if raw_data is None:
            return False

        if key in ("r", "R"):
            target_compress = not active_compress
            try:
                new_result = packetize_for(active_version, active_ecc, target_compress)
            except (CliError, FECError, QRError, ValueError) as exc:
                set_notice(str(exc))
                return True
            active_compress = target_compress
            active_result = new_result
            active_orders = create_playback_orders(
                active_result.source_packet_indices,
                active_result.repair_packet_indices,
                active_strategy,
            )
            cache.clear()
            clear_notice()
            frame_count, loop_start = _frame_positions(active_orders)
            player.update_stream(frame_count, loop_start=loop_start, reset=True, clear=False)
            return True

        if key in ("e", "E"):
            target_ecc = _next_valid_ecc(active_version, active_ecc)
            if target_ecc is None:
                set_notice(f"no other ECC fits V{active_version}")
                return True
            try:
                new_result = packetize_for(active_version, target_ecc, active_compress)
            except (CliError, FECError, QRError, ValueError) as exc:
                set_notice(str(exc))
                return True
            active_ecc = target_ecc
            active_result = new_result
            active_orders = create_playback_orders(
                active_result.source_packet_indices,
                active_result.repair_packet_indices,
                active_strategy,
            )
            cache.clear()
            clear_notice()
            frame_count, loop_start = _frame_positions(active_orders)
            player.update_stream(frame_count, loop_start=loop_start, reset=True, clear=False)
            return True

        version_deltas = {",": -1, "<": -1, ".": 1, ">": 1, "[": -5, "]": 5}
        if key in version_deltas:
            delta = version_deltas[key]
            cols, rows = _terminal_size()
            if delta < 0:
                if active_version <= MIN_QR_VERSION:
                    set_notice(f"already at min V{MIN_QR_VERSION}")
                    return True
                target_version = max(MIN_QR_VERSION, active_version + delta)
                while (
                    target_version < active_version
                    and transport_mtu(target_version, active_ecc) <= 4
                ):
                    target_version += 1
                if target_version == active_version:
                    set_notice(f"V{active_version}-{active_ecc} is smallest valid size")
                    return True
            else:
                max_fit = largest_fitting_version(MAX_QR_VERSION, cols, rows)
                if max_fit is None or active_version >= max_fit:
                    if active_version >= MAX_QR_VERSION:
                        set_notice(f"already at max V{MAX_QR_VERSION}")
                    else:
                        set_notice(f"V{active_version} is max for {cols}x{rows}")
                    return True
                target_version = min(max_fit, active_version + delta)
            try:
                new_result = packetize_for(target_version, active_ecc, active_compress)
            except (CliError, FECError, QRError, ValueError) as exc:
                set_notice(str(exc))
                return True
            active_version = target_version
            active_result = new_result
            active_orders = create_playback_orders(
                active_result.source_packet_indices,
                active_result.repair_packet_indices,
                active_strategy,
            )
            cache.clear()
            clear_notice()
            refresh_viewport()
            frame_count, loop_start = _frame_positions(active_orders)
            player.update_stream(frame_count, loop_start=loop_start, reset=True, clear=True)
            return True

        return False

    frame_count, loop_start = _frame_positions(active_orders)
    player = TerminalPlayer(
        frame_lines,
        frame_count,
        status,
        fps=fps,
        keys=TtyKeySource(),
        loop_start=loop_start,
        on_key=handle_key,
    )
    player.run()
    return 0


def _run(args: argparse.Namespace) -> int:
    if args.fps is not None and not MIN_FPS <= args.fps <= MAX_FPS:
        raise CliError(f"--fps must be between {MIN_FPS} and {MAX_FPS}, got {args.fps}")

    requested_version: int | None = None
    if args.qr_version is not None:
        try:
            requested_version = normalize_version(args.qr_version)
        except QRError as exc:
            raise CliError(str(exc)) from exc
        max_version = _resolve_version(requested_version, args.gif)
    else:
        max_version = _max_terminal_version(args.gif)

    data, is_text, filename, mime = read_input(args.input, args.name, args.mime)
    if not data:
        raise CliError("no input data. Provide a file path or pipe data to stdin.")

    try:
        if requested_version is not None:
            version = max_version
        else:
            preprocessed = preprocess_payload(
                data,
                is_text=is_text,
                compress=not args.raw,
                filename=filename,
                mime_type=mime,
            )
            version = choose_qr_version(preprocessed.data_length, args.ecc, max_version)

        mtu = transport_mtu(version, args.ecc)
        if mtu <= 4:
            raise CliError(
                f"V{version}-{args.ecc} is too small to carry a RaptorQ payload "
                f"(MTU {mtu}); choose a larger version or lower ECC"
            )

        result = packetize(
            data,
            is_text=is_text,
            compress=not args.raw,
            filename=filename,
            mime_type=mime,
            max_transport_payload_size=mtu,
            repair_percent=DEFAULT_RAPTORQ_REPAIR_PERCENT,
        )
        source_frames = len(result.source_packet_indices)
        fps = args.fps if args.fps is not None else choose_fps(source_frames)
        strategy = (
            normalize_playback_strategy(CLI_ORDER_MAP[args.order])
            if args.order is not None
            else choose_order(source_frames)
        )
        orders = create_playback_orders(
            result.source_packet_indices,
            result.repair_packet_indices,
            strategy,
        )
        if args.gif is not None:
            return export_gif(
                args.gif,
                result,
                orders,
                version=version,
                ecc=args.ecc,
                fps=fps,
            )
        return play(
            result,
            orders,
            version=version,
            ecc=args.ecc,
            fps=fps,
            invert=args.invert,
            filename=filename or "stdin",
            mime_type=mime,
            strategy=strategy,
            raw_data=data,
            is_text=is_text,
            metadata_filename=filename,
            compress=not args.raw,
        )
    except (FECError, QRError, ValueError) as exc:
        raise CliError(str(exc)) from exc


def build_decode_parser() -> argparse.ArgumentParser:
    """Create the ``raptorqr decode`` argument parser."""
    parser = argparse.ArgumentParser(
        prog="raptorqr decode",
        description=(
            "Reconstruct a transfer from an animated GIF, a single QR image, "
            "or a directory of QR frame images."
        ),
    )
    parser.add_argument("input", metavar="INPUT", help="GIF, image or directory of frames")
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="write the decoded file here (default: transmitted filename or recovered.bin)",
    )
    parser.add_argument(
        "-s",
        "--stdout",
        action="store_true",
        help="write the decoded bytes to stdout instead of a file",
    )
    return parser


def _safe_output_name(filename: str | None) -> str:
    if not filename:
        return "recovered.bin"
    name = Path(filename.replace("\\", "/")).name
    return name or "recovered.bin"


def _decode_main(argv: Sequence[str]) -> int:
    parser = build_decode_parser()
    args = parser.parse_args(argv)
    try:
        from .decode import DecodeError, decode_source
    except ImportError as exc:
        print(f"raptorqr: {exc}", file=sys.stderr)
        return 1

    try:
        decoded = decode_source(args.input)
    except DecodeError as exc:
        print(f"raptorqr: {exc}", file=sys.stderr)
        return 1

    if args.stdout or (args.output is None and decoded.is_text):
        if decoded.text is not None:
            sys.stdout.write(decoded.text)
        else:
            sys.stdout.buffer.write(decoded.data)
        return 0

    output = Path(args.output) if args.output else Path(_safe_output_name(decoded.filename))
    output.write_bytes(decoded.data)
    print(f"wrote {output}", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "decode":
        return _decode_main(arguments[1:])

    parser = build_parser()
    args = parser.parse_args(arguments)
    try:
        return _run(args)
    except CliError as exc:
        print(f"raptorqr: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
