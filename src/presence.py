"""Is someone standing in front of the door camera? (background subtraction)

Compares each frame with a picture of the EMPTY hallway:
  1. shrink both to 96x128 grayscale and blur a little (removes noise),
  2. match their overall brightness (the camera re-adjusts its exposure
     when someone steps in, which would otherwise "change" every pixel),
  3. coverage = the share of pixels that differ clearly (0.0 to 1.0).

A person close to the door covers a big part of the picture, so coverage
works even when their face is turned away (when face detection can't help).

There are TWO empty-hallway pictures, a dark one and a bright one (night
lamp vs daylight look different even after brightness matching: shadows
move). Coverage is the difference from the CLOSER of the two. A new empty
picture replaces the one it looks most like, so the morning light doesn't
overwrite the night picture. They update themselves at the end of quiet
visits and when the view is still with no face (alerts.StillScene).
Tiny grayscale pictures, kept on the Pi.
"""

import os

import cv2
import numpy as np

DATA = os.path.expanduser("~/.local/share/peephole")
BACKGROUND_FILES = {"dark": os.path.join(DATA, "background_dark.png"),
                    "bright": os.path.join(DATA, "background_bright.png")}
OLD_BACKGROUND_FILE = os.path.join(DATA, "background.png")   # before there were two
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
    def __init__(self, files: dict = BACKGROUND_FILES, old_file: str = OLD_BACKGROUND_FILE):
        self.files = files
        self.backgrounds = {}            # "dark"/"bright" -> small gray picture
        for slot, path in files.items():
            if os.path.exists(path):
                self.backgrounds[slot] = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
        if not self.backgrounds and old_file and os.path.exists(old_file):
            # The single picture from the old version becomes the first one.
            self._store(cv2.imread(old_file, cv2.IMREAD_GRAYSCALE))

    @property
    def ready(self) -> bool:
        return bool(self.backgrounds)

    def coverage(self, image_bgr):
        """0.0-1.0 (vs the closer empty picture), or None if there is none yet."""
        if not self.backgrounds:
            return None
        small = small_gray(image_bgr)
        return min(coverage_between(small, b) for b in self.backgrounds.values())

    def set_background(self, image_bgr) -> str:
        """This frame is the empty hallway. Returns which picture it replaced."""
        return self._store(small_gray(image_bgr))

    def _store(self, small) -> str:
        pictures = dict(self.backgrounds)
        if len(pictures) < 2:
            pictures["new"] = small                  # keep both
        else:                                        # replace the look-alike
            closest = min(pictures, key=lambda k: coverage_between(small, pictures[k]))
            pictures[closest] = small
        # Name them by brightness: the darker one is "dark".
        ordered = sorted(pictures.values(), key=lambda p: float(p.mean()))
        if len(ordered) == 1:
            slot = "dark" if float(small.mean()) < 128 else "bright"
            new = {slot: small}
        else:
            new = {"dark": ordered[0], "bright": ordered[-1]}
        for slot, picture in new.items():
            if self.backgrounds.get(slot) is not picture:
                self._write(self.files[slot], picture)
        for slot in set(self.backgrounds) - set(new):
            if os.path.exists(self.files[slot]):
                os.remove(self.files[slot])
        self.backgrounds = new
        return next(s for s, p in new.items() if p is small)

    @staticmethod
    def _write(path, picture) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp.png"
        cv2.imwrite(tmp, picture)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
