"""Is someone standing in front of the door camera? (background subtraction)

Compares each frame with a picture of the EMPTY hallway:
  1. shrink both to 96x128 grayscale and blur a little (removes noise),
  2. match their overall brightness (the camera re-adjusts its exposure
     when someone steps in, which would otherwise "change" every pixel),
  3. coverage = the share of pixels that differ clearly (0.0 to 1.0).

A person close to the door covers a big part of the picture, so coverage
works even when their face is turned away (when face detection can't help).

The empty-hallway picture updates itself at the end of quiet visits, so it
follows daylight and lamps. It is tiny, grayscale and stays on the Pi.
"""

import os

import cv2
import numpy as np

BACKGROUND_FILE = os.path.expanduser("~/.local/share/peephole/background.png")
SMALL = (96, 128)           # width x height of the comparison picture (upright)
DIFF_LEVEL = 25             # brightness difference (0-255) that counts as "changed"
PRESENT_COVERAGE = 0.10     # 10% of the picture changed = someone is there


def small_gray(image_bgr):
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, SMALL, interpolation=cv2.INTER_AREA)
    return cv2.GaussianBlur(gray, (5, 5), 0)


def coverage_between(small_frame, small_background) -> float:
    """Share of pixels (0..1) that clearly differ, after matching brightness."""
    frame = small_frame.astype(np.float32)
    background = small_background.astype(np.float32)
    frame *= max(np.median(background), 1.0) / max(np.median(frame), 1.0)
    changed = np.abs(frame - background) > DIFF_LEVEL
    return float(changed.mean())


class PresenceMeter:
    def __init__(self, path: str = BACKGROUND_FILE):
        self.path = path
        self.background = cv2.imread(path, cv2.IMREAD_GRAYSCALE) if os.path.exists(path) else None

    @property
    def ready(self) -> bool:
        return self.background is not None

    def coverage(self, image_bgr):
        """0.0-1.0, or None if we don't have an empty-hallway picture yet."""
        if self.background is None:
            return None
        return coverage_between(small_gray(image_bgr), self.background)

    def set_background(self, image_bgr) -> None:
        self.background = small_gray(image_bgr)
        tmp = self.path + ".tmp.png"
        cv2.imwrite(tmp, self.background)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
