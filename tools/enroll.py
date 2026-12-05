#!/usr/bin/env python3
"""Build the familiar gallery from the photo folders.

  ~/.local/share/peephole/faces/<Name>/*.jpg   ->   gallery.npz

Run on the Pi:  python3 tools/enroll.py
Run it again whenever you add or remove photos (it rebuilds from scratch).
Prints only file names and numbers, never the photos themselves.
"""

import os
import sys
from itertools import combinations

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import faces  # noqa: E402

engine = faces.FaceEngine()
gallery = faces.Gallery()
labeled = []                                # (name, embedding) for the self-test

for name in sorted(os.listdir(faces.FACES_DIR)):
    folder = os.path.join(faces.FACES_DIR, name)
    if not os.path.isdir(folder):
        continue
    embs, report = faces.enroll_folder(engine, folder)
    print(f"{name}: {len(embs)} usable photo(s)")
    print("\n".join(report))
    for e in embs:
        gallery.add(name, e)
        labeled.append((name, e))

if not gallery.people:
    sys.exit("no usable photos found")
gallery.save()
print(f"\nsaved {faces.GALLERY_FILE} "
      f"({sum(len(v) for v in gallery.people.values())} embeddings)")

# --- Self-test 1: how similar are photos of the same / different people?
same, diff = [], []
for (n1, e1), (n2, e2) in combinations(labeled, 2):
    (same if n1 == n2 else diff).append(float(np.dot(e1, e2)))
print("\nsimilarity between photos (1.0 = identical):")
if same:
    print(f"  same person:      min {min(same):.2f}  avg {np.mean(same):.2f}  max {max(same):.2f}")
if diff:
    print(f"  different people: min {min(diff):.2f}  avg {np.mean(diff):.2f}  max {max(diff):.2f}")
if same and diff:
    gap = min(same) - max(diff)
    print(f"  gap (worst same - most similar different): {gap:+.2f} "
          + ("-> clearly separated" if gap > 0.1 else "-> some overlap, door-camera photos will help"))

# --- Self-test 2: leave one photo out, recognize it with the rest
print(f"\nleave-one-out test (zones: familiar >= {faces.HIGH}, ask >= {faces.LOW}):")
results = {"familiar": 0, "ask": 0, "unfamiliar": 0, "WRONG": 0}
for i, (name, emb) in enumerate(labeled):
    rest = faces.Gallery()
    for j, (n, e) in enumerate(labeled):
        if j != i:
            rest.add(n, e)
    best_name, best, second = rest.match(emb)
    zone, who = faces.decide(best_name, best, second)
    if zone == "familiar" and who != name:
        zone = "WRONG"
    results[zone] += 1
    print(f"  a {name} photo -> {zone:10} (best: {best_name} {best:.2f}, second {second:.2f})")
print("  totals:", ", ".join(f"{k} {v}" for k, v in results.items()))
