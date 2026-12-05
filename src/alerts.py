"""When to alert:
  1. LingerTracker: an unfamiliar person staying at the door for a long time.
  2. CrisisDetector: a very loud noise + outside motion + a picture far from
     normal, all within a few seconds ("abnormal outside activity").

No hardware in here, so it can be tested with made-up timelines
(see tools/test_alerts.py), like DoorLogic.
"""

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
# All three within WINDOW_S of each other:
#   - outside motion (the outside PIR),
#   - a very loud noise (the mic; a hard knock may count, which is fine),
#   - the picture far from the empty hallway: more covered than any normal
#     visit (normal visits so far: 10-37%).
# And NOT if a familiar face was seen this visit (your rule: familiar -> do nothing).
LOUD_DB = float(os.environ.get("PEEPHOLE_LOUD_DB", "-8"))   # dBFS; hardest knock measured: -11
BIG_COVERAGE = float(os.environ.get("PEEPHOLE_BIG_COVERAGE", "0.50"))
WINDOW_S = 10
DOOR_QUIET_S = 15     # ignore right after YOUR door was open (a slam on the way out)


class CrisisDetector:
    """Feed it one update per processed frame; True once per visit when the
    three signals happen together."""

    def __init__(self, window_s: float = WINDOW_S, door_quiet_s: float = DOOR_QUIET_S,
                 big_coverage: float = BIG_COVERAGE):
        self.window_s, self.door_quiet_s = window_s, door_quiet_s
        self.big_coverage = big_coverage
        self.reset()

    def reset(self) -> None:
        self.big_at = None          # last time the picture was far from normal
        self.big_coverage_seen = 0.0
        self.familiar = False       # a familiar face was seen this visit
        self.alerted = False

    def update(self, now: float, motion_at, loud_at, coverage, door_at,
               familiar_seen: bool = False) -> bool:
        """motion_at / loud_at / door_at: when the outside PIR / a loud noise /
        the door being open (the closet in view) last happened, or None.
        door_at is remembered ACROSS visits: when you leave, the door opens
        before the outside visit starts. coverage: of this frame (None when
        the door is open). Returns True exactly once per visit."""
        if familiar_seen:
            self.familiar = True
        if coverage is not None and coverage >= self.big_coverage:
            self.big_at = now
            self.big_coverage_seen = max(self.big_coverage_seen, coverage)
        recent = lambda t: t is not None and now - t <= self.window_s
        if (not self.alerted and not self.familiar and recent(motion_at) and recent(loud_at) and recent(self.big_at)
                and (door_at is None or now - door_at > self.door_quiet_s)):
            self.alerted = True
            return True
        return False
