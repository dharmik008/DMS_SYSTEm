"""
test_spin360_sharpness.py — picking sharp frames from a walkaround video.

A handheld walkaround smears many frames with motion blur. Extraction swaps a
smeared frame for a clearly sharper neighbour, and otherwise keeps the evenly
spaced frame so the spin turns in even steps.

    pytest test_spin360_sharpness.py
"""
from pathlib import Path

import cv2
import numpy as np
import pytest

from background.spin360 import (
    MIN_SHARPNESS_GAIN, extract_spin_frames, frame_sharpness, sharpness_search_radius,
    spaced_indices,
)

WIDTH, HEIGHT = 160, 120
TOTAL_FRAMES = 100
COUNT = 12
# Each frame paints its own index into a corner, so a test can tell which
# source frame was picked.
INDEX_PATCH = (slice(0, 16), slice(0, 16))


def textured_frame(index: int) -> np.ndarray:
    frame = np.zeros((HEIGHT, WIDTH, 3), np.uint8)
    frame[(np.indices((HEIGHT, WIDTH)).sum(axis=0) // 4) % 2 == 1] = 255   # sharp checkerboard
    frame[INDEX_PATCH] = 2 * index
    return frame


def smeared(frame: np.ndarray, length: int) -> np.ndarray:
    kernel = np.zeros((length, length), np.float32)
    kernel[length // 2, :] = 1 / length
    blurred = cv2.filter2D(frame, -1, kernel)
    blurred[INDEX_PATCH] = frame[INDEX_PATCH]
    return blurred


def softened(frame: np.ndarray) -> np.ndarray:
    """A touch of blur: about 20 % less sharp, under MIN_SHARPNESS_GAIN."""
    soft = cv2.addWeighted(frame, 0.92, smeared(frame, 9), 0.08, 0)
    soft[INDEX_PATCH] = frame[INDEX_PATCH]
    return soft


def write_video(path: Path, changed: dict[int, object]) -> Path:
    """A lossless video; `changed` maps a frame index to a function applied to it."""
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'FFV1'), 10, (WIDTH, HEIGHT))
    for index in range(TOTAL_FRAMES):
        frame = textured_frame(index)
        if index in changed:
            frame = changed[index](frame)
        writer.write(frame)
    writer.release()
    return path


def picked_indices(frames: list[Path]) -> list[int]:
    return [round(cv2.imread(str(path))[INDEX_PATCH].mean() / 2) for path in frames]


@pytest.fixture
def evenly_spaced():
    return spaced_indices(TOTAL_FRAMES, COUNT)


def test_steady_video_keeps_the_evenly_spaced_frames(tmp_path, evenly_spaced):
    video = write_video(tmp_path / 'steady.avi', changed={})

    frames = extract_spin_frames(video, tmp_path, 'f', COUNT)

    assert picked_indices(frames) == evenly_spaced


def test_smeared_frames_are_swapped_for_a_sharp_neighbour(tmp_path, evenly_spaced):
    radius = sharpness_search_radius(TOTAL_FRAMES, COUNT)
    assert radius >= 1
    # Smear every evenly spaced frame, as if each one fell mid-step.
    def mid_step_smear(frame):
        return smeared(frame, 15)

    video = write_video(tmp_path / 'handheld.avi', changed={i: mid_step_smear for i in evenly_spaced})

    frames = extract_spin_frames(video, tmp_path, 'f', COUNT)

    picked = picked_indices(frames)
    for centre, index in zip(evenly_spaced, picked):
        assert index != centre
        assert abs(index - centre) <= radius
    sharp = frame_sharpness(textured_frame(0))
    assert all(frame_sharpness(cv2.imread(str(path))) > 0.9 * sharp for path in frames)


def test_slightly_soft_frames_are_kept_so_the_steps_stay_even(tmp_path, evenly_spaced):
    sharp = textured_frame(0)
    assert frame_sharpness(sharp) < MIN_SHARPNESS_GAIN * frame_sharpness(softened(sharp))
    video = write_video(tmp_path / 'soft.avi', changed={i: softened for i in evenly_spaced})

    frames = extract_spin_frames(video, tmp_path, 'f', COUNT)

    assert picked_indices(frames) == evenly_spaced


def test_search_never_reaches_the_next_frames_window():
    for total, count in ((300, 36), (900, 36), (300, 72), (100, 12), (40, 36)):
        gap = total / count
        assert 2 * sharpness_search_radius(total, count) < gap
