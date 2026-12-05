"""Face recognition: find faces, turn them into embeddings, compare.

How it works (few-shot learning):
  1. YuNet finds faces in a picture (boxes + 5 landmarks: eyes, nose, mouth).
  2. SFace turns each face into an EMBEDDING: 128 numbers, trained so the
     same person gives similar numbers and different people don't.
  3. The GALLERY stores embeddings per familiar person. Recognizing someone
     = finding the most similar stored embedding (cosine similarity).
No training happens here: adding a person is just storing their embeddings.

Privacy: everything (photos, embeddings) stays in ~/.local/share/peephole,
which only your user can read. Nothing here is uploaded anywhere.
"""

import os
import queue
import threading
import time
from dataclasses import dataclass

import cv2
import numpy as np

import motion

DATA_DIR = os.path.expanduser("~/.local/share/peephole")
MODELS_DIR = os.path.join(DATA_DIR, "models")
FACES_DIR = os.path.join(DATA_DIR, "faces")        # faces/<Name>/<photo>.jpg
GALLERY_FILE = os.path.join(DATA_DIR, "gallery.npz")

DETECTOR_MODEL = os.path.join(MODELS_DIR, "face_detection_yunet_2023mar.onnx")
RECOGNIZER_MODEL = os.path.join(MODELS_DIR, "face_recognition_sface_2021dec.onnx")

# ---- Settings -------------------------------------------------------------
DETECT_SCORE = 0.8        # how sure YuNet must be that a box is a face
MIN_FACE_PX = 60          # photos: smaller faces are too blurry to recognize well
LIVE_MIN_FACE_PX = 100    # door camera: smaller (far away) faces gave wrong answers
MOTION_GAP_S = 1.5          # frames further apart than this aren't compared
                          # in testing (a 64 px face scored "unfamiliar"), so skip them
MAX_SIDE = 1280           # shrink big photos first (faster, same accuracy)
# Similarity zones (cosine, -1..1). PROVISIONAL: to be tuned with real data
# from the door camera. OpenCV suggests 0.363 as SFace's same/different line.
HIGH = 0.45               # above: confident match ("familiar")
LOW = 0.30                # below: confident non-match ("unfamiliar")
MARGIN = 0.05             # best vs second-best closer than this: unsure
# ---------------------------------------------------------------------------

IMAGE_TYPES = (".jpg", ".jpeg", ".png", ".bmp", ".webp")


class FaceEngine:
    """The two models. Create once (loading takes ~0.1 s), reuse for every frame."""

    def __init__(self):
        for path in (DETECTOR_MODEL, RECOGNIZER_MODEL):
            if not os.path.exists(path):
                raise FileNotFoundError(f"model missing: {path}")
        self.detector = cv2.FaceDetectorYN.create(DETECTOR_MODEL, "", (320, 320),
                                                  DETECT_SCORE)
        self.recognizer = cv2.FaceRecognizerSF.create(RECOGNIZER_MODEL, "")

    @staticmethod
    def shrink(image):
        """Make the longest side at most MAX_SIDE pixels."""
        h, w = image.shape[:2]
        scale = MAX_SIDE / max(h, w)
        if scale < 1:
            image = cv2.resize(image, (int(w * scale), int(h * scale)),
                               interpolation=cv2.INTER_AREA)
        return image

    def detect(self, image) -> list:
        """All faces in an image, biggest first. Each is YuNet's row of 15
        numbers: x, y, w, h, 5 landmark points (x, y), and a score."""
        h, w = image.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(image)
        if faces is None:
            return []
        return sorted(faces, key=lambda f: f[2] * f[3], reverse=True)

    def embed(self, image, face) -> np.ndarray:
        """128 numbers for one face, scaled to length 1 (so a dot product
        between two embeddings IS their cosine similarity)."""
        aligned = self.recognizer.alignCrop(image, face)   # straighten using eyes
        feature = self.recognizer.feature(aligned).flatten()
        return feature / np.linalg.norm(feature)


def face_size(face) -> int:
    return int(min(face[2], face[3]))


class Gallery:
    """The familiar bucket: name -> list of embeddings."""

    def __init__(self):
        self.people = {}
        # The face thread reads the gallery while the Telegram thread may add
        # to it: a lock makes sure they never touch it at the same moment.
        self._lock = threading.RLock()

    def add(self, name: str, embedding: np.ndarray) -> None:
        with self._lock:
            self.people.setdefault(name, []).append(embedding)

    def save(self, path: str = GALLERY_FILE) -> None:
        names, vectors = [], []
        with self._lock:
            for name, embs in self.people.items():
                names += [name] * len(embs)
                vectors += embs
        tmp = path + ".tmp.npz"
        np.savez(tmp, names=np.array(names), vectors=np.array(vectors))
        os.replace(tmp, path)          # all-or-nothing
        os.chmod(path, 0o600)

    @classmethod
    def load(cls, path: str = GALLERY_FILE) -> "Gallery":
        g = cls()
        if os.path.exists(path):
            data = np.load(path)
            for name, vec in zip(data["names"], data["vectors"]):
                g.add(str(name), vec)
        return g

    def match(self, embedding: np.ndarray):
        """Best person, their similarity, and the second-best person's.
        Each person's score = their best-matching stored embedding."""
        with self._lock:
            scores = sorted(((max(float(np.dot(embedding, e)) for e in embs), name)
                             for name, embs in self.people.items()), reverse=True)
        if not scores:
            return None, -1.0, -1.0
        best_score, best_name = scores[0]
        second = scores[1][0] if len(scores) > 1 else -1.0
        return best_name, best_score, second


def decide(best_name, best, second) -> tuple:
    """Turn a match into one of three zones (your tolerance idea):
    ("familiar", name) / ("ask", name) / ("unfamiliar", None)."""
    if best_name is None or best < LOW:
        return "unfamiliar", None
    if best >= HIGH and best - second >= MARGIN:
        return "familiar", best_name
    return "ask", best_name


def enroll_folder(engine: FaceEngine, folder: str):
    """Embeddings from every readable photo in a folder (one face per photo:
    the biggest). Returns (embeddings, report lines)."""
    embeddings, report = [], []
    for file in sorted(os.listdir(folder)):
        if not file.lower().endswith(IMAGE_TYPES):
            continue                   # e.g. .heic originals (we use the .jpg copies)
        image = cv2.imread(os.path.join(folder, file))  # also applies phone rotation
        if image is None:
            report.append(f"  {file}: could not read")
            continue
        image = FaceEngine.shrink(image)
        faces = engine.detect(image)
        if not faces:
            report.append(f"  {file}: no face found")
            continue
        face = faces[0]
        if face_size(face) < MIN_FACE_PX:
            report.append(f"  {file}: face too small ({face_size(face)} px)")
            continue
        embeddings.append(engine.embed(image, face))
        extra = f", {len(faces) - 1} other face(s) ignored" if len(faces) > 1 else ""
        report.append(f"  {file}: OK (face {face_size(face)} px, "
                      f"detector score {face[14]:.2f}{extra})")
    return embeddings, report


# ---- Live recognition on camera frames -------------------------------------
def upright_bgr(frame, rotate=cv2.ROTATE_90_CLOCKWISE):
    """Camera frame -> image OpenCV can use:
    Picamera2's XBGR8888 is R, G, B, unused; OpenCV wants B, G, R.
    The camera is mounted sideways, so turn the picture upright too
    (YuNet only finds upright faces)."""
    image = cv2.cvtColor(frame, cv2.COLOR_RGBA2BGR)
    if rotate is not None:
        image = cv2.rotate(image, rotate)
    return FaceEngine.shrink(image)

@dataclass
class Sighting:
    """One recognized face in one camera frame."""
    zone: str          # "familiar", "ask" or "unfamiliar"
    name: str | None   # best-matching familiar person (even if not sure)
    best: float        # similarity to that person
    second: float      # similarity to the runner-up
    face_px: int       # face size in pixels (bigger = closer, more reliable)
    at: float          # time.monotonic() when it was seen
    emb: np.ndarray = None   # the face's embedding (for learning / pending visitors)
    crop: np.ndarray = None  # the face with some margin (for Telegram + photos)


def face_crop(image, face, margin: float = 0.6):
    """The face box plus 60% on every side: enough context for a photo, and
    big enough to be re-detected if it's later used for enrollment."""
    x, y, w, h = (int(v) for v in face[:4])
    m = int(margin * max(w, h))
    H, W = image.shape[:2]
    return image[max(0, y - m):min(H, y + h + m), max(0, x - m):min(W, x + w + m)].copy()


@dataclass
class FrameInfo:
    """Everything the face worker learned from one camera frame."""
    sighting: Sighting | None   # the biggest face, recognized (or None)
    coverage: float | None      # share of the picture covered (presence)
    closet: bool                # the door is open (camera sees the closet)
    image: np.ndarray           # the upright frame
    motion: object = None       # motion.Motion: slide since last frame, sharpness...


class FaceWatcher:
    """Background worker: camera frames in, Sightings out.

    submit() never blocks: the queue holds ONE frame, and if the worker is
    still busy, the new frame is simply dropped. So the camera never waits
    for face recognition, and frames can't pile up in memory."""

    def __init__(self, on_result, rotate=cv2.ROTATE_90_CLOCKWISE, presence=None,
                 closet=None):
        self.engine = FaceEngine()
        self.gallery = Gallery.load()
        self.on_result = on_result       # called with a FrameInfo per frame
        self.rotate = rotate             # the camera is mounted sideways
        self.presence = presence         # a PresenceMeter (optional)
        self.closet = closet             # a ClosetDetector (optional)
        self._queue = queue.Queue(maxsize=1)
        self._previous = None            # small gray picture of the last frame...
        self._previous_at = 0.0          # ...and when (for the door-slide measure)

    def submit(self, frame) -> None:
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            pass                         # busy: skip this frame

    def recognize(self, image):
        """Upright image -> Sighting, or None if no big-enough face."""
        found = [f for f in self.engine.detect(image) if face_size(f) >= LIVE_MIN_FACE_PX]
        if not found:
            return None
        face = found[0]                                    # the biggest (closest) one
        emb = self.engine.embed(image, face)
        name, best, second = self.gallery.match(emb)
        zone, _ = decide(name, best, second)
        return Sighting(zone, name, best, second, face_size(face), time.monotonic(),
                        emb, face_crop(image, face))

    def process(self, frame) -> FrameInfo:
        image = upright_bgr(frame, self.rotate)
        closet = bool(self.closet and self.closet.is_closet(image))
        # Presence compares with the HALLWAY picture, so it means nothing
        # while the door is open (the camera then looks inside).
        coverage = (self.presence.coverage(image)
                    if self.presence and not closet else None)
        # Slide since the previous frame - only if that frame is recent (after
        # the camera was off, the "previous" picture is from another time).
        now = time.monotonic()
        previous = self._previous if now - self._previous_at <= MOTION_GAP_S else None
        moved, self._previous = motion.measure(image, previous)
        moved.gap = now - self._previous_at if previous is not None else 0.0
        self._previous_at = now
        return FrameInfo(self.recognize(image), coverage, closet, image, moved)

    def run_forever(self) -> None:
        while True:
            self.on_result(self.process(self._queue.get()))
