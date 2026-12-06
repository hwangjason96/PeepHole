"""When to alert:
  1. LingerTracker: an unfamiliar person staying at the door for a long time.
  2. CrisisDetector: a very loud noise + outside motion + a picture far from
     normal, all within a few seconds ("abnormal outside activity").
  3. EntryWatcher: the door opened; who was at the door just before?
     (alert only when it was an unfamiliar face).
  4. DoorSwing: the door moved (the whole camera picture slid sideways).
  5. CoverWatcher: the camera is covered or blacked out (always alerts).

No hardware in here, so it can be tested with made-up timelines
(see tools/test_alerts.py), like DoorLogic.
"""

import collections
import os

# 2 minutes of (unfamiliar) presence -> alert. For TESTING you can shorten it
# without editing code:  systemctl --user set-environment PEEPHOLE_ALERT_AFTER_S=30
# (then restart; undo with: systemctl --user unset-environment PEEPHOLE_ALERT_AFTER_S)
ALERT_AFTER_S = int(os.environ.get("PEEPHOLE_ALERT_AFTER_S", "120"))
GAP_S = 20            # absences shorter than this don't reset the timer
                      # (people step aside, turn around, check their phone)


class LingerTracker:
    """Feed it one update per processed frame; it says when to alert.

    present:       someone is in view (enough of the picture covered, or a face)
    familiar_seen: a confidently FAMILIAR face is in this frame. Once that
                   happens in a visit, there is no alert for that visit
                   (your rule: familiar -> do nothing)."""

    def __init__(self, alert_after_s: float = ALERT_AFTER_S, gap_s: float = GAP_S):
        self.alert_after_s = alert_after_s
        self.gap_s = gap_s
        self.reset()

    def reset(self) -> None:
        self.present_since = None   # start of the current presence streak
        self.last_present = None
        self.familiar = False
        self.alerted = False

    def update(self, now: float, present: bool, familiar_seen: bool) -> bool:
        """Returns True exactly once per visit: when it's time to alert."""
        if familiar_seen:
            self.familiar = True
        if present:
            gap_too_long = (self.last_present is not None
                            and now - self.last_present > self.gap_s)
            if self.present_since is None or gap_too_long:
                self.present_since = now      # a new streak starts
            self.last_present = now
        elif self.last_present is not None and now - self.last_present > self.gap_s:
            self.present_since = None         # gone for too long: streak over
        if (not self.alerted and not self.familiar and self.present_since is not None
                and now - self.present_since >= self.alert_after_s):
            self.alerted = True
            return True
        return False

    def present_for(self, now: float) -> float:
        return 0.0 if self.present_since is None else now - self.present_since


# ---- Abnormal outside activity ---------------------------------------------
# All within WINDOW_S of each other:
#   - outside motion (the outside PIR),
#   - a very loud noise (the mic; a hard knock may count, which is fine),
#   - the picture far from the empty hallway: more covered than any normal
#     visit (normal visits so far: 10-37%),
#   - AND who it is: an UNFAMILIAR face is in view, OR the view is covered
#     by something that isn't a face (a hand, a body, something thrown).
#     A familiar face filling the view does not count.
LOUD_DB = float(os.environ.get("PEEPHOLE_LOUD_DB", "-8"))   # dBFS; hardest knock measured: -11
BIG_COVERAGE = float(os.environ.get("PEEPHOLE_BIG_COVERAGE", "0.50"))
WINDOW_S = 10
DOOR_QUIET_S = 15     # ignore right after YOUR door was open (a slam on the way out)


class CrisisDetector:
    """Feed it one update per processed frame; True once per visit when the
    signals happen together. After it fires, .reason says why
    ("unfamiliar face" or "view covered")."""

    def __init__(self, window_s: float = WINDOW_S, door_quiet_s: float = DOOR_QUIET_S,
                 big_coverage: float = BIG_COVERAGE):
        self.window_s, self.door_quiet_s = window_s, door_quiet_s
        self.big_coverage = big_coverage
        self.reset()

    def reset(self) -> None:
        self.big_at = None          # last time the picture was far from normal
        self.big_coverage_seen = 0.0
        self.stranger_at = None     # last time an unfamiliar face was in view
        self.covered_at = None      # last time the view was covered with NO face
        self.reason = None
        self.alerted = False

    def update(self, now: float, motion_at, loud_at, coverage, door_at,
               face_zone=None) -> bool:
        """motion_at / loud_at / door_at: when the outside PIR / a loud noise /
        the door being open (the closet in view) last happened, or None.
        door_at is remembered ACROSS visits: when you leave, the door opens
        before the outside visit starts. coverage: of this frame (None when
        the door is open). face_zone: the face in this frame ("familiar",
        "ask", "unfamiliar") or None. Returns True exactly once per visit."""
        big = coverage is not None and coverage >= self.big_coverage
        if big:
            self.big_at = now
            self.big_coverage_seen = max(self.big_coverage_seen, coverage)
            if face_zone is None:
                self.covered_at = now
        if face_zone in ("unfamiliar", "ask"):     # not confidently familiar
            self.stranger_at = now
        recent = lambda t: t is not None and now - t <= self.window_s
        who = ("unfamiliar face" if recent(self.stranger_at)
               else "view covered" if recent(self.covered_at) else None)
        if (not self.alerted and who and recent(motion_at) and recent(loud_at)
                and recent(self.big_at)
                and (door_at is None or now - door_at > self.door_quiet_s)):
            self.alerted, self.reason = True, who
            return True
        return False


# ---- Door opened: who was outside just before? -------------------------------
# The camera is ON the door, so the door is moving/open when the camera picture
# slides sideways (DoorSwing) or the closet is in view (door held open).
# Every opening is logged with who was at the door (outside) just before:
#   a familiar face  -> "familiar"   (even if "unfamiliar" frames were seen too:
#                       live test - YOUR face at a close, odd angle while
#                       moving scored 0.29-0.37 a second after a good 0.5)
#   only unfamiliar (or "Maybe X?") faces -> "unfamiliar face" -> Telegram alert
#   nobody seen      -> "no face"  (e.g. you leaving: the camera faces OUT)
# (A first version also tried to tell "opened from inside" from "from outside"
# with the inside motion sensor and sonar, but both see the DOOR itself swinging
# inward, so they fire on every opening. Live test: 0 of 2 right.)
FACE_BEFORE_S = 60
DOOR_CLOSED_S = 10     # no door movement / closet this long = the door was closed


class EntryWatcher:
    """Feed it every camera frame (across visits). frame() returns a decision
    when the door has just opened, else None:
      "familiar"        a familiar face was at the door just before
      "unfamiliar face" only unfamiliar faces were at the door -> alert
      "no face"         nobody was seen at the door before it opened"""

    ALERT = ("unfamiliar face",)

    def __init__(self, face_before_s=FACE_BEFORE_S, door_closed_s=DOOR_CLOSED_S):
        self.face_before_s, self.door_closed_s = face_before_s, door_closed_s
        self.familiar_at = None
        self.stranger_at = None
        self.door_at = None             # last time the door was moving or open

    def frame(self, now: float, door: bool, face_zone=None):
        """door: the door is moving or open in this frame (swing or closet)."""
        if not door:
            if face_zone == "familiar":
                self.familiar_at = now
            elif face_zone in ("unfamiliar", "ask"):    # not confidently familiar
                self.stranger_at = now
            return None
        previous = self.door_at                         # the door's last opening
        opened = previous is None or now - previous > self.door_closed_s
        self.door_at = now
        if not opened:
            return None                                 # still moving / open
        # Faces count only if seen since the door's last opening: your face
        # from when YOU came in doesn't vouch for whoever opens it next.
        recent = lambda t: (t is not None and now - t <= self.face_before_s
                            and (previous is None or t > previous))
        if recent(self.familiar_at):
            return "familiar"            # someone you know was there
        return "unfamiliar face" if recent(self.stranger_at) else "no face"


# ---- The door moved: the camera picture slid sideways --------------------------
# Measured (tools/motion_watch.py): every door swing had 2+ frames sliding
# 9-20 px with confidence 0.5-0.8; you walking past slid at most 7.5 px with
# confidence ~0 (the background didn't move, only you).
SWING_PX = 8           # sideways slide, pixels of the 96-wide picture
SWING_RESPONSE = 0.5   # how sure the slide measurement must be
SWING_FRAMES = 2       # this many sliding frames...
SWING_WINDOW_S = 4     # ...within this many seconds


class DoorSwing:
    """update() per frame with its motion.Motion -> True while the door is
    swinging (from the 2nd sliding frame, for SWING_WINDOW_S)."""

    def __init__(self, px=SWING_PX, response=SWING_RESPONSE, frames=SWING_FRAMES,
                 window_s=SWING_WINDOW_S):
        self.px, self.response, self.frames, self.window_s = px, response, frames, window_s
        self.slides = collections.deque()

    def update(self, now: float, m) -> bool:
        if m is not None and abs(m.dx) >= self.px and m.response >= self.response:
            self.slides.append(now)
        while self.slides and now - self.slides[0] > self.window_s:
            self.slides.popleft()
        return len(self.slides) >= self.frames


# ---- The camera is covered or blacked out ------------------------------------
# Measured: hand / sleeve ON the lens -> sharpness 2-5 (it's far out of focus);
# hallway 50-84, people close 29-100, quick movement blur >= 6.7 for one frame.
# Brightness did NOT help (light leaks in, the camera brightens itself), except
# for a really dark (dead or taped) camera.
COVER_SHARPNESS = 8    # sharper than this = the camera can see
COVER_DARK = 20        # darker than this (0-255) = blacked out
COVER_S = 3            # covered this long -> alert (one-frame blips don't count)
COVER_CLEAR_S = 10     # uncovered this long -> a new cover alerts again


class CoverWatcher:
    """update() per frame -> True ONCE when the camera has been covered or
    black for COVER_S. Familiar or not: a covered camera always alerts."""

    def __init__(self, sharpness=COVER_SHARPNESS, dark=COVER_DARK, cover_s=COVER_S,
                 clear_s=COVER_CLEAR_S):
        self.sharpness, self.dark, self.cover_s, self.clear_s = sharpness, dark, cover_s, clear_s
        self.covered_since = None
        self.clear_since = None
        self.alerted = False

    @staticmethod
    def why(m, sharpness=COVER_SHARPNESS, dark=COVER_DARK):
        if m.brightness < dark:
            return "blacked out"
        if m.sharpness < sharpness:
            return "covered"
        return None

    def covered(self, m) -> bool:
        return self.why(m, self.sharpness, self.dark) is not None

    def update(self, now: float, m) -> bool:
        if m is None:
            return False
        if self.covered(m):
            self.clear_since = None
            if self.covered_since is None:
                self.covered_since = now
            if not self.alerted and now - self.covered_since >= self.cover_s:
                self.alerted = True
                return True
        else:
            self.covered_since = None
            if self.clear_since is None:
                self.clear_since = now
            if self.alerted and now - self.clear_since >= self.clear_s:
                self.alerted = False       # clear for a while: re-arm
        return False


# ---- The view changed but nothing moves: it's the light, not a person ---------
# Sunrise or a lamp changes how the hallway looks, so the picture differs from
# the saved empty hallway ("someone in view") with nobody there. Then the 2-min
# alert fired and the camera ran for 15 minutes.
# Frame to frame, a person standing still looks just like a light change
# (live test: 0.000 change on most frames). What differs is how it ARRIVED:
# a person walks in (live test: 20% of the picture changed in one frame),
# light creeps in. So, with the picture "different", no face, and almost no
# change from frame to frame:
#   nothing moved in since the view was last clear -> light: re-learn after STILL_S
#   something moved in                             -> likely a person: only after
#                                                     STILL_AFTER_MOVE_S (the
#                                                     2-min alert has gone by then)
STILL_CHANGE = 0.005       # under 0.5% of the picture changed since the last frame
MOVE_CHANGE = 0.05         # 5%+ changed in one frame = something moved in
STILL_S = 30
STILL_AFTER_MOVE_S = 300
STILL_MAX_GAP_S = 2        # frames further apart than this break the streak


class StillScene:
    def __init__(self, still_s: float = STILL_S,
                 still_after_move_s: float = STILL_AFTER_MOVE_S):
        self.still_s = still_s
        self.still_after_move_s = still_after_move_s
        self.since = None          # start of the current still streak
        self.last = None
        self.moved_in = False      # something moved while the view was "different"

    def needed_s(self) -> float:
        return self.still_after_move_s if self.moved_in else self.still_s

    def update(self, now: float, present: bool, face: bool, change) -> bool:
        """present: picture differs from the empty hallway; face: a face in this
        frame; change: motion.Motion.change (None = no previous frame).
        Returns True once when the empty hallway should be re-learned."""
        broken = self.last is not None and now - self.last > STILL_MAX_GAP_S
        self.last = now
        if not present:
            self.moved_in = False            # view clear: start over
        elif change is not None and change >= MOVE_CHANGE:
            self.moved_in = True
        quiet = (present and not face and change is not None
                 and change < STILL_CHANGE)
        if not quiet:
            self.since = None
            return False
        if self.since is None or broken:
            self.since = now                 # a new still streak starts
        if now - self.since >= self.needed_s():
            self.since = None
            self.moved_in = False
            return True
        return False
