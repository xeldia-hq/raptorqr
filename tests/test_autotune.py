"""Tests for smart parameter auto-tuning."""

from __future__ import annotations

import pytest

from raptorqr.autotune import (
    AUTO_MAX_QR_VERSION,
    auto_tune,
    choose_fps,
    choose_order,
    choose_qr_version,
    symbol_capacity,
)


def test_choose_qr_version_single_frame_picks_smallest() -> None:
    # 10 bytes fits in V1-L (symbol_capacity = 17 - 16 = 1? Check dynamically).
    v1_cap = symbol_capacity(1, "L")
    v2_cap = symbol_capacity(2, "L")
    assert choose_qr_version(v2_cap, "L", 30) == 2
    assert choose_qr_version(v2_cap + 1, "L", 30) == 3
    if v1_cap > 0:
        assert choose_qr_version(v1_cap, "L", 30) == 1


def test_choose_qr_version_large_payload_uses_ceiling() -> None:
    assert choose_qr_version(50_000, "L", 18) == 18
    assert choose_qr_version(50_000, "L", 40) == AUTO_MAX_QR_VERSION


def test_choose_qr_version_respects_ecc() -> None:
    cap_l = symbol_capacity(5, "L")
    cap_h = symbol_capacity(5, "H")
    assert cap_l > cap_h
    assert choose_qr_version(cap_l, "L", 30) == 5
    assert choose_qr_version(cap_l, "H", 30) > 5


def test_choose_qr_version_zero_payload() -> None:
    assert choose_qr_version(0, "L", 10) == 10


@pytest.mark.parametrize(
    ("source_frames", "expected_fps"),
    [
        (0, 2),
        (1, 2),
        (2, 8),
        (5, 8),
        (6, 12),
        (20, 12),
        (21, 15),
        (60, 15),
        (61, 20),
        (200, 20),
    ],
)
def test_choose_fps(source_frames: int, expected_fps: int) -> None:
    assert choose_fps(source_frames) == expected_fps


@pytest.mark.parametrize(
    ("source_frames", "expected_order"),
    [
        (1, "fast-start"),
        (10, "fast-start"),
        (11, "balanced"),
        (50, "balanced"),
        (51, "even-spread"),
        (200, "even-spread"),
    ],
)
def test_choose_order(source_frames: int, expected_order: str) -> None:
    assert choose_order(source_frames) == expected_order


def test_auto_tune_combines_results() -> None:
    tuned = auto_tune(payload_size=25, ecc="L", max_version=25, source_frame_count=1)
    assert tuned.version == choose_qr_version(25, "L", 25)
    assert tuned.fps == 2
    assert tuned.strategy == "fast-start"
