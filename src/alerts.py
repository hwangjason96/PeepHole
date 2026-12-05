"""When to alert: an unfamiliar person staying at the door for a long time.

No hardware in here, so it can be tested with made-up timelines
(see tools/test_alerts.py), like DoorLogic.
"""

import os

# 5 minutes of (unfamiliar) presence -> alert. For TESTING you can shorten it
# without editing code:  systemctl --user set-environment PEEPHOLE_ALERT_AFTER_S=30
# (then restart; undo with: systemctl --user unset-environment PEEPHOLE_ALERT_AFTER_S)
ALERT_AFTER_S = int(os.environ.get("PEEPHOLE_ALERT_AFTER_S", "300"))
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
