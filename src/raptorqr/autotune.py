"""Smart parameter selection based on payload size, frame count, and viewport.

Chooses QR version, playback FPS, and frame order when the user does not pass
explicit overrides on the CLI:

* **QR version**: for small payloads that fit in a single RaptorQ frame, pick
  the smallest version that holds the payload (easier and faster to scan).
  Otherwise pick the largest version that fits the terminal, capped at
  :data:`AUTO_MAX_QR_VERSION` (V30) for reliable camera scanning.
* **FPS**: scales conservatively with source frame count (1 -> 2 FPS,
  2-5 -> 8 FPS, 6-20 -> 12 FPS, 21-60 -> 15 FPS, >60 -> 20 FPS).
* **Order**: ``fast-start`` for <=10 source frames, ``balanced`` for 11-50,
  ``even-spread`` for >50.
"""

from __future__ import annotations

from dataclasses import dataclass

from .fec import PAYLOAD_ID_BYTES
from .protocol import PACKET_OVERHEAD
from .qr import MIN_QR_VERSION, max_byte_capacity, normalize_version
from .scheduler import PlaybackStrategy

#: Upper cap for auto-selected QR version on very large screens.
AUTO_MAX_QR_VERSION = 30


@dataclass(frozen=True)
class AutoTuneResult:
    """Resolved playback parameters chosen by auto-tuning."""

    version: int
    fps: int
    strategy: PlaybackStrategy


def symbol_capacity(version: int, ecc: str) -> int:
    """Net RaptorQ symbol bytes carried in a single frame for ``version``/``ecc``."""
    return max_byte_capacity(version, ecc) - PACKET_OVERHEAD - PAYLOAD_ID_BYTES


def choose_qr_version(payload_size: int, ecc: str, max_version: int) -> int:
    """Select the best QR version in ``1..min(max_version, AUTO_MAX_QR_VERSION)``.

    If ``payload_size`` fits inside a single RaptorQ symbol within that range,
    returns the smallest matching version for maximum scannability.  Otherwise
    returns the ceiling version to maximize throughput and minimize frame count.
    """
    ceiling = min(normalize_version(max_version), AUTO_MAX_QR_VERSION)
    if payload_size <= 0:
        return min(ceiling, max(MIN_QR_VERSION, ceiling))

    for version in range(MIN_QR_VERSION, ceiling + 1):
        cap = symbol_capacity(version, ecc)
        if cap > 0 and payload_size <= cap:
            return version

    return ceiling


def choose_fps(source_frame_count: int) -> int:
    """Select a conservative playback FPS from the number of source frames."""
    if source_frame_count <= 1:
        return 2
    if source_frame_count <= 5:
        return 8
    if source_frame_count <= 20:
        return 12
    if source_frame_count <= 60:
        return 15
    return 20


def choose_order(source_frame_count: int) -> PlaybackStrategy:
    """Select a playback ordering strategy from the number of source frames."""
    if source_frame_count <= 10:
        return "fast-start"
    if source_frame_count <= 50:
        return "balanced"
    return "even-spread"


def auto_tune(
    payload_size: int,
    ecc: str,
    max_version: int,
    source_frame_count: int,
) -> AutoTuneResult:
    """Compute recommended ``(version, fps, strategy)`` for a transfer."""
    return AutoTuneResult(
        version=choose_qr_version(payload_size, ecc, max_version),
        fps=choose_fps(source_frame_count),
        strategy=choose_order(source_frame_count),
    )
