#!/usr/bin/env python3
"""Enroll a familiar person using the DOOR CAMERA itself.

Run on the Pi:  python3 tools/enroll_camera.py <Name> [seconds] [max_photos]
                e.g. python3 tools/enroll_camera.py Jason 30 8

The person stands in front of the door camera and moves a little (turn the
head slightly, glasses on/off, step closer/further). The tool keeps up to
max_photos DIFFERENT-looking frames, saves the face crops into
~/.local/share/peephole/faces/<Name>/, and rebuilds the gallery.

Why: photos from a phone look different from the door camera (angle,
lighting, colors). Examples from the real camera match what Peephole sees.

Only one program can use the camera, so this pauses the Peephole service
and starts it again at the end (even if something goes wrong).
"""

import os
import re
import subprocess
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces  # noqa: E402

DUPLICATE = 0.92        # skip frames this similar to one we already kept
MIN_GAP_S = 0.7         # and at most one kept frame per 0.7 s
MARGIN = 0.6            # crop = face box + 60% on every side (so it's re-detectable)

if len(sys.argv) < 2 or not re.fullmatch(r"[A-Za-z0-9_-]+", sys.argv[1]):
    sys.exit("usage: python3 tools/enroll_camera.py <Name> [seconds] [max_photos]"
             "   (Name: letters, digits, _ or -)")
name = sys.argv[1]
seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 30
max_photos = int(sys.argv[3]) if len(sys.argv) > 3 else 8
folder = os.path.join(faces.FACES_DIR, name)


def service(action: str) -> None:
    subprocess.run(["systemctl", "--user", action, "peephole"], check=True)


def crop(image, face):
    x, y, w, h = (int(v) for v in face[:4])
    m = int(MARGIN * max(w, h))
    H, W = image.shape[:2]
    return image[max(0, y - m):min(H, y + h + m), max(0, x - m):min(W, x + w + m)]


was_running = subprocess.run(["systemctl", "--user", "is-active", "--quiet",
                              "peephole"]).returncode == 0
if was_running:
    print("pausing the peephole service (it holds the camera)...")
    service("stop")

saved = []
try:
    from picamera2 import Picamera2

    engine = faces.FaceEngine()
    current = faces.Gallery.load().people.get(name, [])
    os.makedirs(folder, mode=0o700, exist_ok=True)

    picam2 = Picamera2()
    picam2.configure(picam2.create_preview_configuration(
        main={"size": (1296, 972)}))       # same as Peephole uses
    picam2.start()
    time.sleep(1.0)                        # let exposure and colors settle
    print(f"watching for {seconds:.0f} s: {name}, stand in front of the door camera "
          "and move a little (turn your head, glasses on/off, closer/further)")

    kept, last_kept, frames, faceless, small = [], 0.0, 0, 0, 0
    stamp = time.strftime("%Y%m%d-%H%M%S")
    end = time.monotonic() + seconds
    while time.monotonic() < end and len(kept) < max_photos:
        frames += 1
        image = faces.upright_bgr(picam2.capture_array("main"))
        found = engine.detect(image)
        if not found:
            faceless += 1
            continue
        face = found[0]
        if faces.face_size(face) < faces.LIVE_MIN_FACE_PX:
            small += 1
            continue
        if time.monotonic() - last_kept < MIN_GAP_S:
            continue
        emb = engine.embed(image, face)
        if any(float(np.dot(emb, k)) > DUPLICATE for k in kept):
            continue                       # looks the same as one we have
        kept.append(emb)
        last_kept = time.monotonic()
        path = os.path.join(folder, f"door_{stamp}_{len(kept)}.jpg")
        cv2.imwrite(path, crop(image, face), [cv2.IMWRITE_JPEG_QUALITY, 92])
        os.chmod(path, 0o600)
        saved.append(path)
        vs = (f", similarity to current {name} photos: "
              f"{max(float(np.dot(emb, c)) for c in current):.2f}") if current else ""
        print(f"  kept {len(kept)}/{max_photos} (face {faces.face_size(face)} px{vs})",
              flush=True)

    picam2.stop()
    picam2.close()
    print(f"\n{frames} frames looked at: {len(saved)} kept, {faceless} without a face, "
          f"{small} with a face under {faces.LIVE_MIN_FACE_PX} px")
finally:
    if was_running:
        service("start")
        print("peephole service started again (it still uses the OLD gallery)")

if saved:
    print("\nrebuilding the gallery with the new door-camera photos:\n")
    subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "enroll.py")])
    if was_running:
        service("restart")
        print("\npeephole service restarted with the NEW gallery")
else:
    print("nothing saved: was the face big enough and facing the camera?")
