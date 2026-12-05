"""The USB microphone, shared by everything that listens.

Only ONE program can record from the mic at a time ("Device or resource
busy"), so there is one Mic. Whoever needs it calls mic.start("name") and
mic.stop("name") (like camera_on/off): it records only while someone is
using it.

What it keeps: for every 30 ms of sound, TWO numbers (loudness in dBFS and
how much of it is in the voice range). The audio itself is thrown away as
soon as those numbers are computed: nothing can be played back.

Used by:
  - the let-in check: "did someone TALK after the door opened?"
  - the crisis check: "was there a very LOUD noise?"
"""

import collections
import re
import subprocess
import threading
import time

import numpy as np

RATE = 16000
FRAME_S = 0.03                   # 30 ms pieces
FRAME = int(FRAME_S * RATE)
KEEP_S = 120                     # remember the last 2 minutes of numbers


def find_mic():
    """The USB mic's ALSA name, looked up by NAME (its card number can change
    when other USB devices are plugged in)."""
    out = subprocess.run(["arecord", "-l"], capture_output=True, text=True).stdout
    m = re.search(r"card (\d+): .*USB PnP Sound Device", out)
    return f"plughw:{m.group(1)},0" if m else None


def frame_levels(samples: np.ndarray):
    """Raw samples -> (dBFS, voice share) for each 30 ms piece.
    dBFS: 0 = loudest possible, about -50 = quiet room."""
    n = len(samples) // FRAME
    if n == 0:
        return np.empty(0), np.empty(0)
    pieces = samples[:n * FRAME].reshape(n, FRAME).astype(np.float32)
    rms = np.sqrt((pieces ** 2).mean(axis=1)) + 1e-6
    db = 20 * np.log10(rms / 32768)
    spectrum = np.abs(np.fft.rfft(pieces, axis=1)) ** 2
    freqs = np.fft.rfftfreq(FRAME, 1 / RATE)
    voice = spectrum[:, (freqs >= 300) & (freqs <= 3400)].sum(axis=1)
    return db, voice / (spectrum.sum(axis=1) + 1e-9)


def speechy_seconds(db: np.ndarray, voice_share: np.ndarray) -> float:
    """Seconds that sound like speech: louder than the room's background
    (by 12+ dB) AND mostly in the voice range (300-3400 Hz). Not a full
    voice detector, but it ignores steady hum and most bangs and rumbles."""
    if len(db) == 0:
        return 0.0
    floor = np.percentile(db, 20)                     # the room's quiet level
    speechy = (db > floor + 12) & (voice_share > 0.6)
    return float(speechy.sum() * FRAME_S)


def speech_seconds(samples: np.ndarray) -> float:
    return speechy_seconds(*frame_levels(samples))


class Mic:
    def __init__(self, device=None):
        self.device = device if device is not None else find_mic()
        self.users = set()
        self._levels = collections.deque(maxlen=int(KEEP_S / FRAME_S))  # (t, db, share)
        self._lock = threading.Lock()
        self._proc = None

    @property
    def available(self) -> bool:
        return self.device is not None

    def start(self, user: str) -> None:
        with self._lock:
            self.users.add(user)
            if self._proc is None and self.available:
                self._proc = subprocess.Popen(
                    ["arecord", "-D", self.device, "-f", "S16_LE", "-r", str(RATE),
                     "-c", "1", "-t", "raw", "-q"],
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                threading.Thread(target=self._read, args=(self._proc,),
                                 name="mic", daemon=True).start()

    def stop(self, user: str) -> None:
        with self._lock:
            self.users.discard(user)
            if not self.users and self._proc is not None:
                self._proc.terminate()
                self._proc = None

    def _read(self, proc) -> None:
        """Background thread: 0.3 s of sound at a time -> numbers -> discard."""
        while True:
            data = proc.stdout.read(FRAME * 10 * 2)          # 2 bytes per sample
            if len(data) < FRAME * 2:
                break
            end = time.monotonic()
            db, share = frame_levels(np.frombuffer(data, dtype=np.int16))
            with self._lock:
                for i in range(len(db)):
                    self._levels.append((end - (len(db) - i) * FRAME_S, db[i], share[i]))
        proc.wait()

    def levels(self, since: float, until: float = float("inf")):
        """(dBFS array, voice-share array) heard between two monotonic times."""
        with self._lock:
            got = [(d, s) for t, d, s in self._levels if since <= t <= until]
        if not got:
            return np.empty(0), np.empty(0)
        db, share = zip(*got)
        return np.array(db), np.array(share)

    def loudest(self, since: float, until: float = float("inf")) -> float:
        """Loudest 30 ms piece in dBFS (-100 if nothing was heard)."""
        db, _ = self.levels(since, until)
        return float(db.max()) if len(db) else -100.0

    def last_loud(self, level_db: float):
        """When the last 30 ms piece at or above level_db was heard (None if
        not in the last KEEP_S), and how loud the loudest one was."""
        with self._lock:
            loud = [(t, d) for t, d, _ in self._levels if d >= level_db]
        if not loud:
            return None, None
        return loud[-1][0], max(d for _, d in loud)

    def speech_seconds(self, since: float, until: float) -> float:
        return speechy_seconds(*self.levels(since, until))
