"""Learning who gets let in: the three signals and the pending-visitor store.

"Let in" (your rule) = all three, in one visit:
  1. the door opens: the camera is ON the door, so it suddenly sees the
     brown closet inside (ClosetDetector),
  2. a face is seen in front of the closet (that's who came in),
  3. speech is heard right after (SpeechListener).
Each unfamiliar face that's let in gets +1 in the PendingVisitors store.
At LETINS_TO_FAMILIAR you're asked on Telegram whether to make them familiar.

Privacy: audio is analyzed as it's recorded and never saved. Face crops of
pending visitors stay in ~/.local/share/peephole/pending (owner-only).
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

import cv2
import numpy as np

DATA_DIR = os.path.expanduser("~/.local/share/peephole")
CLOSET_FILE = os.path.join(DATA_DIR, "closet_hist.npy")
PENDING_DIR = os.path.join(DATA_DIR, "pending")

# ---- Settings -------------------------------------------------------------
CLOSET_MATCH = 0.70        # color similarity to the closet picture (-1..1)
                           # PROVISIONAL: tools/set_closet.py prints real values
SPEECH_WINDOW_S = 30       # listen this long after the door opens
SPEECH_NEEDED_S = 1.0      # this much speech-like sound counts as "talking"
PENDING_MATCH = 0.40       # same unfamiliar visitor as before? (face similarity)
# Your rule: let in 10 times -> ask to make familiar. For TESTING:
#   systemctl --user set-environment PEEPHOLE_LETINS_TO_FAMILIAR=1   (then restart)
LETINS_TO_FAMILIAR = int(os.environ.get("PEEPHOLE_LETINS_TO_FAMILIAR", "10"))
# ---------------------------------------------------------------------------


# ---- 1. The door is open: the camera sees the closet ------------------------
def color_hist(image_bgr):
    """Color fingerprint of a picture: how much of each hue/saturation it has.
    Robust to a person standing in part of the picture."""
    small = cv2.resize(image_bgr, (96, 128), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [30, 32], [0, 180, 0, 256])
    return cv2.normalize(hist, None, 1.0, 0.0, cv2.NORM_L1).flatten()


class ClosetDetector:
    def __init__(self, path: str = CLOSET_FILE):
        self.path = path
        self.reference = np.load(path) if os.path.exists(path) else None

    @property
    def ready(self) -> bool:
        return self.reference is not None

    def score(self, image_bgr) -> float:
        """1.0 = same colors as the closet picture, 0 or less = unrelated."""
        return float(cv2.compareHist(self.reference.astype(np.float32),
                                     color_hist(image_bgr).astype(np.float32),
                                     cv2.HISTCMP_CORREL))

    def is_closet(self, image_bgr) -> bool:
        return self.ready and self.score(image_bgr) >= CLOSET_MATCH

    def save_reference(self, images_bgr) -> None:
        self.reference = np.mean([color_hist(i) for i in images_bgr], axis=0)
        tmp = self.path + ".tmp.npy"
        np.save(tmp, self.reference)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)


# ---- 2. Someone talks: the USB microphone -----------------------------------
def find_mic():
    """The USB mic's ALSA name, looked up by NAME (its card number can change
    when other USB devices are plugged in)."""
    out = subprocess.run(["arecord", "-l"], capture_output=True, text=True).stdout
    m = re.search(r"card (\d+): .*USB PnP Sound Device", out)
    return f"plughw:{m.group(1)},0" if m else None


def speech_seconds(samples: np.ndarray, rate: int = 16000) -> float:
    """How many seconds sound like speech: louder than the room's background
    (by 12+ dB) AND mostly in the voice range (300-3400 Hz). Not a full
    voice detector, but it ignores steady hum and most bangs and rumbles."""
    frame = int(0.03 * rate)                          # 30 ms pieces
    n = len(samples) // frame
    if n == 0:
        return 0.0
    pieces = samples[:n * frame].reshape(n, frame).astype(np.float32)
    rms = np.sqrt((pieces ** 2).mean(axis=1)) + 1e-6
    db = 20 * np.log10(rms / 32768)
    floor = np.percentile(db, 20)                     # the room's quiet level
    spectrum = np.abs(np.fft.rfft(pieces, axis=1)) ** 2
    freqs = np.fft.rfftfreq(frame, 1 / rate)
    voice = spectrum[:, (freqs >= 300) & (freqs <= 3400)].sum(axis=1)
    voice_share = voice / (spectrum.sum(axis=1) + 1e-9)
    speechy = (db > floor + 12) & (voice_share > 0.6)
    return float(speechy.sum() * frame / rate)


class SpeechListener:
    """Records SPEECH_WINDOW_S from the mic on a background thread and keeps
    only one number: seconds of speech. The audio itself is never stored."""

    def __init__(self):
        self.device = find_mic()
        self.result = None           # None until done, then seconds of speech
        self._thread = None

    @property
    def available(self) -> bool:
        return self.device is not None

    def start(self) -> None:
        if self._thread is None and self.available:
            self._thread = threading.Thread(target=self._run, name="speech", daemon=True)
            self._thread.start()

    def _run(self) -> None:
        try:
            raw = subprocess.run(
                ["arecord", "-D", self.device, "-f", "S16_LE", "-r", "16000", "-c", "1",
                 "-t", "raw", "-q", "-d", str(SPEECH_WINDOW_S)],
                capture_output=True, timeout=SPEECH_WINDOW_S + 10).stdout
            self.result = speech_seconds(np.frombuffer(raw, dtype=np.int16))
        except (subprocess.SubprocessError, OSError):
            self.result = 0.0

    def wait(self, timeout: float) -> float:
        """Seconds of speech heard (0.0 if not started or failed)."""
        if self._thread is None:
            return 0.0
        self._thread.join(timeout)
        return self.result or 0.0


# ---- 3. Remembering unfamiliar visitors who were let in ---------------------
class PendingVisitors:
    """Unfamiliar people who were let in, with a count each.

    pending/<id>/  face_N.jpg  (crops)   emb.npy  (embeddings)   meta.json
    """

    def __init__(self, root: str = PENDING_DIR):
        self.root = root
        os.makedirs(root, mode=0o700, exist_ok=True)
        self._lock = threading.Lock()

    def _ids(self):
        return sorted(d for d in os.listdir(self.root)
                      if os.path.isdir(os.path.join(self.root, d)))

    def meta(self, pid: str) -> dict:
        with open(os.path.join(self.root, pid, "meta.json")) as f:
            return json.load(f)

    def _write_meta(self, pid: str, meta: dict) -> None:
        path = os.path.join(self.root, pid, "meta.json")
        with open(path + ".tmp", "w") as f:
            json.dump(meta, f)
        os.replace(path + ".tmp", path)

    def embeddings(self, pid: str) -> np.ndarray:
        return np.load(os.path.join(self.root, pid, "emb.npy"))

    def match(self, embedding):
        """(id, similarity) of the most similar pending visitor, or (None, -1)."""
        best = (None, -1.0)
        for pid in self._ids():
            sim = float(np.max(self.embeddings(pid) @ embedding))
            if sim > best[1]:
                best = (pid, sim)
        return best

    def record_letin(self, embedding, crop) -> tuple:
        """+1 let-in for this face (a new pending visitor if unknown).
        Returns (id, count)."""
        with self._lock:
            pid, sim = self.match(embedding)
            if pid is None or sim < PENDING_MATCH:
                # date + a random part: two new visitors in the same second
                # must not get the same id (a test caught that)
                pid = time.strftime("v%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
                os.makedirs(os.path.join(self.root, pid), mode=0o700)
                meta, embs = {"count": 0, "first": time.time(), "asked": False}, \
                    np.empty((0, len(embedding)), np.float32)
            else:
                meta, embs = self.meta(pid), self.embeddings(pid)
            meta["count"] += 1
            meta["last"] = time.time()
            n = meta["count"]
            img = os.path.join(self.root, pid, f"face_{n}.jpg")
            cv2.imwrite(img, crop, [cv2.IMWRITE_JPEG_QUALITY, 92])
            os.chmod(img, 0o600)
            np.save(os.path.join(self.root, pid, "emb.npy"),
                    np.vstack([embs, embedding[None, :]]))
            self._write_meta(pid, meta)
            return pid, n

    def best_crop(self, pid: str):
        files = sorted(f for f in os.listdir(os.path.join(self.root, pid))
                       if f.endswith(".jpg"))
        return cv2.imread(os.path.join(self.root, pid, files[-1])) if files else None

    def mark_asked(self, pid: str) -> None:
        with self._lock:
            meta = self.meta(pid)
            meta["asked"] = True
            self._write_meta(pid, meta)

    def promote(self, pid: str, faces_dir: str, name: str) -> list:
        """Move their face crops into faces/<name>/ (so tools/enroll.py keeps
        them in future rebuilds). Returns the new photo paths."""
        with self._lock:
            src = os.path.join(self.root, pid)
            dst = os.path.join(faces_dir, name)
            os.makedirs(dst, mode=0o700, exist_ok=True)
            moved = []
            for f in sorted(os.listdir(src)):
                if f.endswith(".jpg"):
                    target = os.path.join(dst, f"letin_{pid}_{f}")
                    shutil.move(os.path.join(src, f), target)
                    moved.append(target)
            shutil.rmtree(src)
            return moved

    def forget(self, pid: str) -> None:
        with self._lock:
            shutil.rmtree(os.path.join(self.root, pid), ignore_errors=True)
