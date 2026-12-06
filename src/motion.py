"""Camera-motion measurements: did the DOOR move, and is the lens COVERED?

The camera is mounted on the door, so when the door swings, the camera turns
with it: the WHOLE picture slides sideways at once. A person walking past
only changes the part of the picture they're in. So, comparing each frame
with the previous one:

  shift        how far the whole picture slid (pixels, in the small picture)
               and how sure we are (response, 0..1). cv2.phaseCorrelate.
And for each frame on its own:

  brightness   average brightness (0-255): a dead or taped-over camera is dark,
  detail       how much the picture varies (std dev),
  change       share of the picture (0..1) that differs from the previous
               frame. A light change (sunrise) creeps slowly: ~0 per frame.
               A person, even standing still, sways a little.
  sharpness    how much fine detail (edges) there is. A hand ON the lens is
               far out of focus: almost no sharp edges, even when light leaks
               around it and the camera brightens its exposure (we measured:
               a hand on the lens did NOT look dark or flat).

(A "border change" measure was tried and dropped: one border of the view
looks the same even while the camera turns.)

Small grayscale pictures only: fast, and nothing is stored.
"""

from dataclasses import dataclass

import cv2
import numpy as np

SMALL = (96, 128)          # width x height (upright), same as presence.py
SHARP_SIZE = (288, 384)    # sharpness needs a bit more resolution
CHANGE_LEVEL = 25          # brightness difference (0-255) that counts as "changed"


@dataclass
class Motion:
    dx: float              # sideways slide since the previous frame (pixels of 96)
    dy: float
    response: float        # how sure the slide measurement is (0..1)
    brightness: float      # 0-255
    detail: float          # std dev of brightness
    sharpness: float       # fine edges (variance of the Laplacian)
    gap: float = 0.0       # seconds since the frame it was compared with (0 = none)
    change: float | None = None   # share changed since that frame (None = no frame)


def small_gray(image_bgr):
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    return cv2.resize(gray, SMALL, interpolation=cv2.INTER_AREA).astype(np.float32)


def _normalized(gray):
    """Same picture at a standard brightness (the camera's auto-exposure
    changes brightness when someone steps in; that isn't motion)."""
    return gray * (128.0 / max(float(np.median(gray)), 1.0))


_WINDOW = None


def sharpness(image_bgr) -> float:
    gray = cv2.cvtColor(image_bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.resize(gray, SHARP_SIZE, interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(gray, cv2.CV_32F).var())


def measure(image_bgr, previous=None):
    """image_bgr: this upright frame; previous: small_gray of the frame before
    (or None). Returns (Motion, small_gray of this frame) - keep the second
    and pass it as `previous` next time."""
    global _WINDOW
    gray = small_gray(image_bgr)
    brightness, detail, sharp = float(gray.mean()), float(gray.std()), sharpness(image_bgr)
    if previous is None:
        return Motion(0.0, 0.0, 0.0, brightness, detail, sharp), gray
    a, b = _normalized(previous), _normalized(gray)
    if _WINDOW is None:
        _WINDOW = cv2.createHanningWindow((SMALL[0], SMALL[1]), cv2.CV_32F)
    (dx, dy), response = cv2.phaseCorrelate(a, b, _WINDOW)
    change = float((np.abs(a - b) > CHANGE_LEVEL).mean())
    return Motion(float(dx), float(dy), float(response), brightness, detail, sharp,
                  change=change), gray
