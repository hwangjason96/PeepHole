#!/usr/bin/env python3
"""Peephole: the program that runs from boot.

Rule 2 (this version):
  inside motion (GPIO 27) wakes the program up. While there is motion
  (or the screen is on) it keeps measuring the distance:
  - someone closer than NEAR_CM for NEAR_CONFIRM_S -> screen + camera on
  - nobody near for OFF_DELAY_S                      -> screen + camera off
  - no motion and screen off                         -> back to sleep

The display and camera are OFF by default. The sonar is only used
while the inside motion sensor is active, so at rest the program sleeps.

Two threads:
  - main thread:       Qt (the window that shows the camera) + Picamera2
  - background thread: the door loop (motion, sonar, DoorLogic)
The door loop asks the main thread to switch the screen via MainThread.call().
"""

import json
import logging
import os
import signal
import statistics
import subprocess
import sys
import threading
import time

import requests
from gpiozero import DigitalInputDevice, DigitalOutputDevice
from picamera2 import Picamera2
from picamera2.previews.qt import QGlPicamera2
from PyQt5.QtCore import QObject, QRect, Qt, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QPainter
from PyQt5.QtWidgets import QApplication, QVBoxLayout, QWidget

import alerts
import crime
import cv2
import faces
import letin
import presence
import sound
from desk import Desk
from telegram_bot import Telegram

# ---- Settings (pins match README.md) -----------------------------------
PIR_INSIDE_PIN = 27
PIR_OUTSIDE_PIN = 22
SONAR_TRIG_PIN = 23
SONAR_ECHO_PIN = 24
DISPLAY_OUTPUT = "DSI-2"   # the Touch Display 2, as the Pi names it
# The camera is mounted sideways, so we rotate the whole screen while the
# camera is showing. If the picture is upside down, use "normal" instead.
CAMERA_ROTATION = "180"    # wlr-randr transform: normal, 90, 180, 270

NEAR_CM = 100              # "someone is at the door" if closer than this
NEAR_CONFIRM_S = 0         # must stay near this long before the screen turns on
                           # (0 = right away; 1.0 ignores people walking across)
OFF_DELAY_S = 10           # screen stays on this long after they leave
PIR_WARMUP_S = 60          # motion sensors give false alarms right after power-on
CAMERA_SIZE = (1296, 972)  # preview resolution (a native mode of the OV5647)
FACE_EVERY_S = 0.33        # send ~3 frames a second to face recognition
OUTSIDE_IDLE_S = 15        # Rule 1: camera stops this long after motion/faces end
MAX_VISIT_S = 15 * 60      # Rule 1 safety limit (e.g. if lighting fools coverage)
DISPLAY_GUARD_S = 30       # every 30 s: display awake but shouldn't be? sleep it
                           # (0 = guard off, e.g. to use the desktop on the Pi)
HEARTBEAT_EVERY_S = 300    # "I'm alive" ping to Healthchecks.io every 5 minutes
HEARTBEAT_RETRY_S = 30     # after a failed ping, try again this soon
# Secrets (like HEALTHCHECK_URL) are NOT in this file. They live in
# ~/.config/peephole/secrets.env, which systemd loads (see the .service file).
# -------------------------------------------------------------------------

log = logging.getLogger("peephole")


class Sonar:
    """HC-SR04 style distance sensor. Measures only when asked (saves power)."""

    SPEED_OF_SOUND_CM_S = 34300
    TIMEOUT_S = 0.03       # no echo in 30 ms = nothing within ~5 m

    def __init__(self, trig_pin: int, echo_pin: int):
        self.trig = DigitalOutputDevice(trig_pin)
        self.echo = DigitalInputDevice(echo_pin, pull_up=False)

    def _ping_cm(self):
        # A 10 microsecond pulse on TRIG makes the sensor send a click.
        self.trig.on()
        time.sleep(0.00001)
        self.trig.off()
        # ECHO goes HIGH for as long as the sound took to come back.
        start = time.monotonic()
        while not self.echo.value:
            if time.monotonic() - start > self.TIMEOUT_S:
                return None
        rise = time.monotonic()
        while self.echo.value:
            if time.monotonic() - rise > self.TIMEOUT_S:
                return None
        round_trip = time.monotonic() - rise
        return round_trip * self.SPEED_OF_SOUND_CM_S / 2  # there and back

    def distance_cm(self):
        """Median of 3 pings, so one bad reading doesn't count. None = nothing seen."""
        readings = []
        for _ in range(3):
            d = self._ping_cm()
            if d is not None:
                readings.append(d)
            time.sleep(0.06)  # let the last echo die out
        return statistics.median(readings) if readings else None


class TextPanel(QWidget):
    """A black panel that draws text rotated 90 degrees.

    The whole screen is rotated so the sideways camera looks upright, so
    normal text would look sideways too. We rotate the text back: in
    screen coordinates, "up" for the viewer is the LEFT edge."""

    def __init__(self):
        super().__init__()
        self.lines = []
        self.setStyleSheet("background: black")

    def set_lines(self, lines) -> None:
        self.lines = list(lines)
        self.update()                      # ask Qt to repaint

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), Qt.black)
        if not self.lines:
            return
        # Turn the drawing coordinates 90 degrees counter-clockwise, so text
        # runs bottom-to-top and its top points to the left edge.
        p.translate(0, self.height())
        p.rotate(-90)
        margin = 16
        box = QRect(margin, margin, self.height() - 2 * margin, self.width() - 2 * margin)
        title_font, body_font = QFont("Sans", 15, QFont.Bold), QFont("Sans", 13)
        p.setPen(QColor("#ffd54f"))      # amber title
        p.setFont(title_font)
        used = p.boundingRect(box, Qt.TextWordWrap, self.lines[0])
        p.drawText(box, Qt.TextWordWrap, self.lines[0])
        box.setTop(used.bottom() + 12)
        p.setPen(Qt.white)
        p.setFont(body_font)
        for line in self.lines[1:]:
            used = p.boundingRect(box, Qt.TextWordWrap, line)
            if used.bottom() > box.bottom():
                break                      # out of room: stop rather than overlap
            p.drawText(box, Qt.TextWordWrap, line)
            box.setTop(used.bottom() + 10)
        p.end()


class CameraWindow(QWidget):
    """Full-screen window: [text panel] [camera, exact 4:3] [text panel]."""

    def __init__(self, view: QWidget):
        super().__init__()
        self.setStyleSheet("background: black")
        self.setCursor(Qt.BlankCursor)     # hide the mouse pointer
        self.view = view
        self.top_panel, self.bottom_panel = TextPanel(), TextPanel()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.top_panel, 1)    # the two panels share the
        layout.addWidget(view)                 # space the camera doesn't use
        layout.addWidget(self.bottom_panel, 1)

    def set_dark(self) -> None:
        """All black: camera picture hidden, text cleared. The window itself
        stays up, covering the desktop, so waking the screen never shows it."""
        self.view.hide()
        self.top_panel.set_lines([])
        self.bottom_panel.set_lines([])

    def resizeEvent(self, event) -> None:
        # Camera height = width * 3/4, so the picture fills its area exactly.
        self.view.setFixedHeight(self.width() * CAMERA_SIZE[1] // CAMERA_SIZE[0])
        super().resizeEvent(event)


class Screen:
    """The display plus the live camera view on it."""

    def __init__(self):
        # Open the camera once and keep it STOPPED (not streaming) until needed.
        # Opening takes ~0.2-0.3 s; starting an open camera only ~0.2 s.
        self.picam2 = Picamera2()
        self.picam2.configure(
            self.picam2.create_preview_configuration(main={"size": CAMERA_SIZE}))
        self.picam2.post_callback = self._on_frame
        # Who needs the camera right now: "screen" (Rule 2) and/or "outside"
        # (Rule 1). It streams while this set is not empty.
        self.camera_users = set()
        self._wake_at = None                 # set while waiting to light the panel
        self.crime_watch = None              # set by main() if home is configured
        self.frame_sink = None               # set by main(): gets frames for faces
        self._last_sent = 0.0
        # The camera view (keep_ar = never stretch) inside our window.
        self.view = QGlPicamera2(self.picam2, keep_ar=True)
        self.window = CameraWindow(self.view)

    # How the display is switched:
    #   - The desktop keeps the display ENABLED all the time. Re-enabling a
    #     disabled display often fails on the Pi 5 ("Swapchain ... failed test"
    #     in ~/.xsession-errors), so we never disable it.
    #   - "Off" means asleep (wlopm, a.k.a. DPMS): panel and backlight off.

    @staticmethod
    def _wlr(*args: str) -> None:
        """Change a display setting with wlr-randr, retrying for up to ~30 s."""
        for attempt in range(60):
            result = subprocess.run(["wlr-randr", "--output", DISPLAY_OUTPUT, *args],
                                    capture_output=True)
            if result.returncode == 0:
                return
            time.sleep(0.5)
        raise RuntimeError(f"wlr-randr {' '.join(args)} kept failing")

    @staticmethod
    def _is_enabled() -> bool:
        out = subprocess.run(["wlr-randr", "--json"], capture_output=True,
                             text=True, check=True).stdout
        return any(o["name"] == DISPLAY_OUTPUT and o["enabled"]
                   for o in json.loads(out))

    @staticmethod
    def _is_awake() -> bool:
        # `wlopm` with no arguments prints lines like "DSI-2 on".
        out = subprocess.run(["wlopm"], capture_output=True, text=True).stdout
        return f"{DISPLAY_OUTPUT} on" in out

    # Avoiding the desktop flash (each rule below was found by testing):
    #   1. ANY wlr-randr change (even the same rotation) WAKES a sleeping
    #      display. So the screen stays in CAMERA_ROTATION all the time.
    #   2. While the display sleeps, the desktop doesn't place or draw windows,
    #      so a window shown during sleep only appears AFTER waking (desktop
    #      visible in between). So our window stays up full-screen ALL the time,
    #      covering the desktop, and is turned black instead of hidden.
    #   off: black window -> let the desktop draw it -> SLEEP
    #   on:  WAKE (shows the black window) -> camera picture appears
    def _transform(self):
        out = subprocess.run(["wlr-randr", "--json"], capture_output=True,
                             text=True, check=True).stdout   # reading doesn't wake it
        return next((o.get("transform") for o in json.loads(out)
                     if o["name"] == DISPLAY_OUTPUT), None)

    def ensure_ready(self) -> None:
        """Enabled + rotated for the camera. Only changes anything after boot
        (or if something else changed it), and then wakes the display, so
        callers put it back to sleep right after."""
        if not self._is_enabled():
            log.warning("display was disabled, enabling it")
            self._wlr("--on")
        if self._transform() != CAMERA_ROTATION:
            log.info("rotating the screen for the camera (%s -> %s)",
                     self._transform(), CAMERA_ROTATION)
            self._wlr("--transform", CAMERA_ROTATION)

    def _wake(self) -> None:
        subprocess.run(["wlopm", "--on", DISPLAY_OUTPUT], check=True)
        if not self._is_awake():
            raise RuntimeError("display did not wake up")

    def _sleep(self) -> None:
        subprocess.run(["wlopm", "--off", DISPLAY_OUTPUT], check=True)
        if self._is_awake():
            raise RuntimeError("display did not go to sleep")

    @staticmethod
    def _let_desktop_draw(seconds: float) -> None:
        """Give Qt and the desktop time to put our latest picture on screen."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            QApplication.processEvents()
            time.sleep(0.03)

    def start(self) -> None:
        """At startup: rotate, then put up our black window WHILE AWAKE (the
        desktop ignores full-screen requests from windows created while the
        display sleeps: they stay tiny), let it be drawn, then sleep.
        Afterwards the window is always what's on screen."""
        self.ensure_ready()
        self.window.set_dark()
        self._wake()                         # a short blink at startup only
        self.window.showFullScreen()
        self._let_desktop_draw(1.0)
        size = (self.window.width(), self.window.height())
        if size[0] < 300 or size[1] < 300:
            log.warning("camera window is only %dx%d (not full-screen)", *size)
        self._sleep()
        log.info("screen ready: black %dx%d window up, display asleep", *size)

    def guard(self) -> None:
        """Screen guard (every DISPLAY_GUARD_S, main thread): the display must
        only be awake when Peephole shows the camera. Anything else that wakes
        it (e.g. a touch on the touchscreen) gets undone, and logged."""
        if not self.showing() and self._is_awake():
            log.warning("display was awake without Peephole (a touch?): "
                        "putting it back to sleep")
            self.window.showFullScreen()     # in case something closed/moved it
            self._sleep()

    # ---- camera sharing (call these on the main thread) ----
    def camera_on(self, user: str) -> bool:
        """Start streaming if nobody else is using the camera.
        Returns True if this call actually started it."""
        started = not self.camera_users
        self.camera_users.add(user)
        if started:
            self.picam2.start()
        return started

    def camera_off(self, user: str) -> None:
        """Stop streaming once the last user is gone."""
        if user in self.camera_users:
            self.camera_users.discard(user)
            if not self.camera_users:
                self.picam2.stop()

    # ---- Rule 2: screen + camera ----
    def on(self) -> None:
        start = time.monotonic()
        self.ensure_ready()                  # normally does nothing (see above)
        # Crime info: read from the cache, so this is instant (no internet).
        self.window.top_panel.set_lines(self.crime_watch.lines() if self.crime_watch else [])
        self.window.bottom_panel.set_lines([])
        self.window.view.show()
        if not self.camera_on("screen"):
            log.info("camera already running (outside motion)")
        self._wake()                         # shows our window: black, then camera
        self._wake_at = start                # _on_frame logs when the picture comes
        log.info("SCREEN ON  (lit after %.2f s)", time.monotonic() - start)

    def showing(self) -> bool:
        return "screen" in self.camera_users

    def _on_frame(self, request) -> None:
        """Picamera2 calls this for every frame. With a Qt preview, that happens
        on the MAIN thread, so keep it quick: no face work here."""
        if self._wake_at is not None:
            log.info("camera picture after %.2f s", time.monotonic() - self._wake_at)
            self._wake_at = None
        # A few frames a second go to face recognition (it can't use all 28).
        now = time.monotonic()
        if self.frame_sink is not None and now - self._last_sent >= FACE_EVERY_S:
            self._last_sent = now
            # copy: the camera reuses this memory as soon as we return
            self.frame_sink(request.make_array("main").copy())

    def off(self) -> None:
        self._wake_at = None
        self.window.set_dark()               # black window (never hidden)...
        if self._is_awake():
            self._let_desktop_draw(0.15)     # ...actually on screen...
        self._sleep()                        # ...before the panel goes dark
        self.camera_off("screen")            # keeps streaming if Rule 1 needs it
        log.info("SCREEN OFF (display%s)",
                 "; camera still on for outside motion" if self.camera_users else " + camera")

    def close(self) -> None:
        if self.camera_users:
            self.camera_users.clear()
            self.picam2.stop()
        self.picam2.close()                  # give the camera back to the system


LOG_CHANGE_CM = 10        # only log distance when it moves at least this much
_last_logged = None       # (near?, distance) from the last time we logged


def someone_near(sonar: Sonar) -> bool:
    global _last_logged
    d = sonar.distance_cm()
    near = d is not None and d < NEAR_CM
    # Log only real changes: near/far flipped, or distance moved a lot.
    changed = (_last_logged is None
               or near != _last_logged[0]
               or (d is None) != (_last_logged[1] is None)
               or (d is not None and abs(d - _last_logged[1]) >= LOG_CHANGE_CM))
    if changed:
        log.info("distance: %s (%s)",
                 "nothing in range" if d is None else f"{d:.0f} cm",
                 "NEAR" if near else "far")
        _last_logged = (near, d)
    return near


class DoorLogic:
    """Decides whether the screen should be on. No hardware in here,
    so it can be tested with made-up readings (see tools/test_logic.py)."""

    def __init__(self):
        self.screen_on = False
        self.near_since = None   # when the current "near" streak started
        self.far_since = None    # when the current "far" streak started

    def update(self, now: float, near: bool) -> bool:
        """Feed one distance result; returns whether the screen should be on."""
        if near:
            self.far_since = None
            if self.near_since is None:
                self.near_since = now
            if not self.screen_on and now - self.near_since >= NEAR_CONFIRM_S:
                self.screen_on = True
        else:
            self.near_since = None   # one "far" reading restarts the confirm
            if self.screen_on:
                if self.far_since is None:
                    self.far_since = now
                if now - self.far_since >= OFF_DELAY_S:
                    self.screen_on = False
                    self.far_since = None
        return self.screen_on


def wait_for_pir_warmup() -> None:
    uptime = time.clock_gettime(time.CLOCK_BOOTTIME)
    if uptime < PIR_WARMUP_S:
        log.info("motion sensors warming up, waiting %.0f s", PIR_WARMUP_S - uptime)
        time.sleep(PIR_WARMUP_S - uptime)


class MainThread(QObject):
    """Lets the background thread run a function on Qt's main thread.

    Qt windows (and our camera preview) may only be touched from the main
    thread. call(fn) sends fn there and WAITS until it has finished, so to
    the door loop it feels like an ordinary function call."""

    _run = pyqtSignal(object)
    _post = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        # BlockingQueuedConnection: queue it for the main thread, then wait.
        self._run.connect(self._execute, Qt.BlockingQueuedConnection)
        # QueuedConnection: queue it and carry on without waiting.
        self._post.connect(self._execute_later, Qt.QueuedConnection)

    def _execute_later(self, fn) -> None:
        try:
            fn()
        except Exception:
            log.exception("main-thread job failed")

    def post(self, fn) -> None:
        """Run fn on the main thread soon; don't wait for it."""
        self._post.emit(fn)

    def _execute(self, job) -> None:
        fn, result = job
        try:
            fn()
        except BaseException as e:   # hand the error back to the caller
            result["error"] = e

    def call(self, fn) -> None:
        result = {}
        self._run.emit((fn, result))
        if "error" in result:
            raise result["error"]


def door_loop(screen: Screen, main_thread: MainThread) -> None:
    """Runs on the background thread: motion -> distance -> screen on/off."""
    inside = DigitalInputDevice(PIR_INSIDE_PIN, pull_up=False)
    sonar = Sonar(SONAR_TRIG_PIN, SONAR_ECHO_PIN)

    wait_for_pir_warmup()
    while True:
        # IDLE: sleep until the inside motion sensor fires (no CPU used).
        log.info("idle")
        inside.wait_for_active()
        log.info("inside motion")
        global _last_logged
        _last_logged = None  # always log the first reading of a new event

        # WATCHING: measure while there's motion or the screen is on.
        logic = DoorLogic()
        showing = False
        while inside.is_active or showing:
            want = logic.update(time.monotonic(), someone_near(sonar))
            if want and not showing:
                main_thread.call(screen.on)
            elif showing and not want:
                main_thread.call(screen.off)
            showing = want
            time.sleep(0.1)  # one reading already takes ~0.2 s
        log.info("no motion and screen off")


class Visits:
    """Collects face recognition results while the camera runs.

    - logs when the answer changes (not every frame),
    - shows who it is in the screen's bottom panel when the screen is on,
    - at the end of a Rule 1 visit, logs ONE summary using each person's best
      score over the whole visit (one good frame beats many blurry ones)."""

    def __init__(self, screen: Screen, main_thread: MainThread, telegram=None,
                 presence_meter=None, desk=None, pending=None, mic=None, entry=None):
        self.screen, self.main_thread = screen, main_thread
        self.telegram = telegram             # Telegram, or None
        self.presence = presence_meter       # PresenceMeter, or None
        self.desk = desk                     # Desk (Telegram questions), or None
        self.pending = pending               # letin.PendingVisitors, or None
        self.mic = mic                       # sound.Mic, or None
        self.entry = entry                   # alerts.EntryWatcher, or None
        self.stranger_image = None           # last outside frame with a non-familiar face
        self.outside_image = None            # last outside frame (door closed)
        self.clear_image = None              # last frame the camera could see through
        self.swing = alerts.DoorSwing()      # door moving? (picture slides sideways)
        self.cover = alerts.CoverWatcher()   # camera covered / blacked out?
        self._swinging = False
        self._lock = threading.Lock()
        self.last_face_at = 0.0
        self.last_present_at = 0.0
        self.door_seen_at = None             # last time the closet was in view (any rule)
        self.active = False                  # a Rule 1 visit is in progress
        self._reset()

    def _reset(self):
        self.started_at = time.monotonic()
        self.face_frames = 0
        self.best = {}                   # name -> best similarity this visit
        self.biggest_face = 0
        self._last_answer = None
        self.tracker = alerts.LingerTracker()
        self.crisis = alerts.CrisisDetector()
        self.still = alerts.StillScene()     # "different" but frozen = light change
        self.motion_at = None            # last outside PIR motion (outside_loop sets it)
        self.snapshot = None             # photo for the alert: biggest face, or latest
        self.last_image = None
        self.last_coverage = None
        self.last_closet = False
        self._was_present = False
        # "Let in" signals for this visit
        self.door_open_at = None         # when the camera first saw the closet
        self.closet_face = None          # biggest face seen in front of the closet
        self.ask_face = None             # best "Maybe X?" face seen outside

    def start(self) -> None:
        with self._lock:
            self._reset()
            self.active = True
        if self.mic is not None:
            self.mic.start("visit")      # loud noises (crisis check)

    def motion(self) -> None:
        """outside_loop: the outside motion sensor is active right now."""
        self.motion_at = time.monotonic()

    def add(self, info) -> None:
        """Called by the face worker thread for every processed frame."""
        s, coverage, closet, image = info.sighting, info.coverage, info.closet, info.image
        now = time.monotonic()
        # Presence/alerts are about someone OUTSIDE: not while the door is open.
        present = not closet and (s is not None or (
            coverage is not None and coverage >= presence.PRESENT_COVERAGE))
        door_opened = False
        m = info.motion
        with self._lock:
            self.last_image, self.last_coverage, self.last_closet = image, coverage, closet
            # The door is moving (picture slides) or held open (closet in view)
            swinging = self.swing.update(now, m)
            swing_started = swinging and not self._swinging
            self._swinging = swinging
            door = closet or swinging
            covered = m is not None and self.cover.covered(m)
            cover_alert = self.cover.update(now, m)
            if not covered:
                self.clear_image = image
            if door:
                self.door_seen_at = now      # even outside a visit (you leaving)
            elif not covered:
                self.outside_image = image
                if s is not None and s.zone != "familiar":
                    self.stranger_image = image
            entry = (self.entry.frame(now, door, s.zone if s is not None else None)
                     if self.entry is not None else None)
            entry_photo = self.stranger_image if entry == "unfamiliar face" else self.outside_image
            if closet and self.active:
                if self.door_open_at is None:
                    self.door_open_at, door_opened = now, True
                    self.tracker.familiar = True     # you answered the door: no alert
                    if self.pending is not None and self.mic is not None:
                        self.mic.start("speech")     # listen for talking (30 s)
                if s is not None and (self.closet_face is None
                                      or s.face_px > self.closet_face.face_px):
                    self.closet_face = s
            if (s is not None and not closet and s.zone == "ask"
                    and (self.ask_face is None or s.best > self.ask_face.best)):
                self.ask_face = s
            if present:
                self.last_present_at = now
                # Alert photo: the frame with the biggest face so far, else the latest.
                if s is not None and s.face_px >= self.biggest_face:
                    self.snapshot = image
                elif self.snapshot is None or not self.face_frames:
                    self.snapshot = image
            presence_changed = present != self._was_present
            self._was_present = present
            alert = self.active and self.tracker.update(
                now, present, s is not None and s.zone == "familiar")
            loud_at, loudest = (self.mic.last_loud(alerts.LOUD_DB)
                                if self.mic is not None else (None, None))
            relearn = (self.active and self.presence is not None and m is not None
                       and not door and not covered
                       and self.still.update(now, present, s is not None, m.change))
            crisis = self.active and self.crisis.update(
                now, self.motion_at, loud_at, coverage, self.door_seen_at,
                s.zone if s is not None else None)
        if m is not None and abs(m.dx) >= 4 and m.response >= 0.25:
            # Every notable slide, so a missed door swing can be explained later
            log.info("slide %+.1f px (sure %.2f, %.2f s since last frame, sharp %.0f)",
                     m.dx, m.response, m.gap, m.sharpness)
        if swing_started:
            log.info("door moved (camera picture slid %+.0f px)", m.dx)
        if cover_alert:
            self._send_cover(alerts.CoverWatcher.why(m))
        if door_opened:
            log.info("door opened (camera sees the closet)%s",
                     ": listening for speech" if self.pending is not None
                     and self.mic is not None else "")
        if presence_changed:
            log.info("%s", "someone in view" + (f" (coverage {coverage:.0%})"
                     if coverage is not None else "") if present else "view clear")
        if relearn:
            slot = self.presence.set_background(image)
            log.info("view still with no face (%.0f%% different from the empty "
                     "hallway): light change, re-learned the %s hallway picture",
                     (coverage or 0) * 100, slot)
        if alert:
            self._send_alert()
        if crisis:
            self._send_crisis(image, loudest)
        if entry is not None:
            self._door_opened(entry, entry_photo)
        if s is None:
            return
        with self._lock:
            self.last_face_at = s.at
            self.face_frames += 1
            self.biggest_face = max(self.biggest_face, s.face_px)
            if s.name is not None:
                self.best[s.name] = max(self.best.get(s.name, -1.0), s.best)
            answer = (s.zone, s.name if s.zone != "unfamiliar" else None)
            changed = answer != self._last_answer
            self._last_answer = answer
        if changed:
            log.info("face: %s (best %s %.2f, second %.2f, face %d px)",
                     label(s.zone, s.name), s.name, s.best, s.second, s.face_px)
        if self.screen.showing():
            lines = [label(s.zone, s.name), f"match {s.best:.2f}"]
            self.main_thread.post(lambda: self.screen.window.bottom_panel.set_lines(lines))

    def face_seen_within(self, seconds: float) -> bool:
        return time.monotonic() - self.last_face_at < seconds

    def present_within(self, seconds: float) -> bool:
        return time.monotonic() - self.last_present_at < seconds

    def _send_alert(self) -> None:
        """Unfamiliar person for ALERT_AFTER_S: photo + text to Telegram.
        Sent from its own short-lived thread (slow internet must not block)."""
        with self._lock:
            minutes = self.tracker.present_for(time.monotonic()) / 60
            ranked = sorted(self.best.items(), key=lambda kv: kv[1], reverse=True)
            snapshot = self.snapshot
        who = (f"Closest familiar match: {ranked[0][0]} {ranked[0][1]:.2f} (not confident)"
               if ranked else "No face seen clearly.")
        caption = (f"🚪 Someone unfamiliar has been at your door for "
                   f"{minutes:.0f} min ({time.strftime('%-I:%M %p')}).\n{who}")
        log.warning("ALERT: unfamiliar person at the door for %.1f min", minutes)
        self._send(caption, snapshot)

    def _send_crisis(self, image, loudest) -> None:
        """Loud noise + outside motion + picture far from normal, together."""
        with self._lock:
            covered = self.crisis.big_coverage_seen
            reason = self.crisis.reason
        who = ("An unfamiliar face is in view." if reason == "unfamiliar face"
               else "The camera view is covered (no face visible).")
        caption = (f"⚠️ Abnormal outside activity detected ({time.strftime('%-I:%M %p')}).\n"
                   f"Loud noise ({loudest:.0f} dBFS) + motion outside + "
                   f"{covered:.0%} of the picture changed.\n{who}\n"
                   "(A hard knock can also cause this.)")
        log.warning("ALERT: abnormal outside activity (noise %.0f dBFS, %.0f%% covered, %s)",
                    loudest, covered * 100, reason)
        self._send(caption, image)

    def _send_cover(self, why) -> None:
        """Camera covered or black for COVER_S: ALWAYS alert (familiar or not)."""
        with self._lock:
            photo = self.clear_image
        caption = (f"📷 Camera {'blacked out' if why == 'blacked out' else 'covered'} "
                   f"({time.strftime('%-I:%M %p')}).\n"
                   f"It can't see for {alerts.COVER_S}+ seconds "
                   f"({'too dark' if why == 'blacked out' else 'something is on the lens'}).\n"
                   "(Photo: the last clear view before that.)")
        log.warning("ALERT: camera %s", why)
        self._send(caption, photo)

    def _door_opened(self, decision, photo) -> None:
        """The door just opened: log who was at the door before; a stranger
        -> Telegram."""
        log.info("door opened: %s", {
            "familiar": "a familiar face was at the door just before",
            "unfamiliar face": "an UNFAMILIAR face was at the door just before",
            "no face": "nobody was seen at the door before"}[decision])
        if decision not in alerts.EntryWatcher.ALERT:
            return
        caption = (f"🚪 Door opened, and an unfamiliar face was at the door just before "
                   f"({time.strftime('%-I:%M %p')}).\n"
                   "(Photo: the unfamiliar face, before the door opened.)")
        log.warning("ALERT: door opened after an unfamiliar face")
        self._send(caption, photo)

    def _send(self, caption, snapshot) -> None:
        if self.telegram is None or not self.telegram.enabled:
            log.warning("alert NOT sent: Telegram isn't set up")
            return

        def send():
            ok = False
            if snapshot is not None:
                encoded, jpeg = cv2.imencode(".jpg", snapshot, [cv2.IMWRITE_JPEG_QUALITY, 85])
                ok = encoded and self.telegram.send_photo(jpeg.tobytes(), caption)
            if not ok:
                ok = self.telegram.send_text(caption)   # at least the text
            log.info("alert %s", "sent to Telegram" if ok else "could not be sent")
        threading.Thread(target=send, name="alert", daemon=True).start()

    def end(self) -> None:
        with self._lock:
            self.active = False
            seconds = time.monotonic() - self.started_at
            # Teach the presence meter what "empty" looks like: the last frame,
            # if nobody has been in it for a while (camera stops 15 s after
            # the last activity, so the end of a visit is usually empty).
            empty = (self.last_image is not None and not self.face_seen_within(10)
                     and not self.last_closet          # door shut: hallway view
                     and (self.last_coverage is None
                          or self.last_coverage < presence.PRESENT_COVERAGE
                          or seconds >= MAX_VISIT_S))
            if empty and self.presence is not None:
                slot = self.presence.set_background(self.last_image)
                log.info("empty-hallway picture updated (%s)", slot)
            # What the let-in / question checks need (they run after the lock)
            door_open_at, closet_face = self.door_open_at, self.closet_face
            ask_face = self.ask_face
            zone = None
            if not self.face_frames:
                log.info("visit ended after %.0f s: no face seen", seconds)
            else:
                ranked = sorted(self.best.items(), key=lambda kv: kv[1], reverse=True)
                name, best = ranked[0] if ranked else (None, -1.0)
                second = ranked[1][1] if len(ranked) > 1 else -1.0
                zone, _ = faces.decide(name, best, second)
                log.info("visit ended after %.0f s: %s | %d face frames, biggest face %d px, "
                         "best scores: %s", seconds, label(zone, name), self.face_frames,
                         self.biggest_face, ", ".join(f"{n} {v:.2f}" for n, v in ranked))
        if self.mic is not None:
            self.mic.stop("visit")
        # Waiting for the speech result can take up to 30 s: do it on its own
        # thread so the next visit isn't delayed.
        threading.Thread(target=self._after_visit, name="learn", daemon=True,
                         args=(door_open_at, closet_face, ask_face, zone)).start()

    def _heard_talking(self, door_open_at) -> float:
        """Seconds of speech in the SPEECH_WINDOW_S after the door opened."""
        if self.mic is None:
            return 0.0
        until = door_open_at + letin.SPEECH_WINDOW_S
        time.sleep(max(0.0, until - time.monotonic() + 0.5))   # let the window finish
        talked = self.mic.speech_seconds(door_open_at, until)
        self.mic.stop("speech")
        return talked

    def _after_visit(self, door_open_at, closet_face, ask_face, zone) -> None:
        """Your two learning rules, checked once per visit."""
        letin_counted = False
        if door_open_at is not None and self.pending is not None:
            talked = self._heard_talking(door_open_at)
            if closet_face is None:
                log.info("let-in check: door opened, but no face in front of the closet")
            elif talked < letin.SPEECH_NEEDED_S:
                log.info("let-in check: door + face, but no talking heard (%.1f s)", talked)
            elif closet_face.zone == "familiar":
                log.info("let in: %s (already familiar; %.1f s of talking)",
                         closet_face.name, talked)
                letin_counted = True
            else:
                pid, count = self.pending.record_letin(closet_face.emb, closet_face.crop)
                letin_counted = True
                log.info("let in: unfamiliar visitor %s, now %d/%d times (%.1f s of talking)",
                         pid, count, letin.LETINS_TO_FAMILIAR, talked)
                if (count >= letin.LETINS_TO_FAMILIAR and self.desk is not None
                        and not self.pending.meta(pid).get("asked")):
                    self.desk.ask_promote(pid, count)
        # "Maybe X?" -> ask you (only if the visit wasn't settled otherwise)
        if (ask_face is not None and zone == "ask" and not letin_counted
                and self.desk is not None):
            self.desk.ask_maybe(ask_face.name, ask_face.best, ask_face.emb, ask_face.crop)


def label(zone: str, name) -> str:
    return {"familiar": f"{name}", "ask": f"Maybe {name}?",
            "unfamiliar": "Unfamiliar face"}[zone]


def outside_loop(screen: Screen, main_thread: MainThread, visits: Visits) -> None:
    """Rule 1: outside motion -> camera on (screen stays OFF) -> recognize.
    Keeps running while there's motion, a face, or someone covering the
    picture (a person standing still doesn't trigger a motion sensor);
    stops OUTSIDE_IDLE_S after all three end, or after MAX_VISIT_S."""
    outside = DigitalInputDevice(PIR_OUTSIDE_PIN, pull_up=False)
    wait_for_pir_warmup()
    while True:
        outside.wait_for_active()          # sleeps, no CPU, until motion outside
        log.info("outside motion: camera on (screen off)")
        visits.start()
        visits.motion()
        main_thread.call(lambda: screen.camera_on("outside"))
        started = last_activity = time.monotonic()
        while time.monotonic() - last_activity < OUTSIDE_IDLE_S:
            if outside.is_active:
                visits.motion()
            if (outside.is_active or visits.face_seen_within(2)
                    or visits.present_within(2)):
                last_activity = time.monotonic()
            if time.monotonic() - started > MAX_VISIT_S:
                log.info("visit reached %d min: stopping (safety limit)", MAX_VISIT_S // 60)
                break
            time.sleep(0.5)
        main_thread.call(lambda: screen.camera_off("outside"))
        visits.end()
        log.info("outside quiet: camera off%s",
                 "" if not screen.camera_users else " (still on for the screen)")


class Heartbeat:
    """Tells Healthchecks.io "Peephole is alive" every HEARTBEAT_EVERY_S.

    If the pings stop (power cut, crash, frozen Pi, no internet), Healthchecks
    notices and alerts you. If one of our worker threads has died, we ping
    /fail so you hear about it right away instead of waiting for the silence."""

    def __init__(self, threads: list):
        self.url = os.environ.get("HEALTHCHECK_URL", "").strip()
        self.threads = threads
        self.last_ok = None              # did the last ping work? (log changes only)
        if self.url:
            log.info("heartbeat on, every %d s", HEARTBEAT_EVERY_S)
        else:
            log.warning("heartbeat off: HEALTHCHECK_URL not set in "
                        "~/.config/peephole/secrets.env")

    def beat(self) -> None:
        """Runs on the main thread (so it also proves Qt is still responsive)."""
        if not self.url:
            return
        healthy = all(t.is_alive() for t in self.threads)
        url = self.url if healthy else self.url + "/fail"
        # The request runs on its own short-lived thread: a slow network
        # must never freeze the screen.
        threading.Thread(target=self._send, args=(url, healthy),
                         name="heartbeat", daemon=True).start()

    def _send(self, url: str, healthy: bool) -> None:
        try:
            requests.get(url, timeout=10).raise_for_status()
            ok = True
        except requests.RequestException as e:
            ok = False
            error = type(e).__name__     # never log the URL: it is a secret
        if ok != self.last_ok:           # log only when it changes
            if ok:
                log.info("heartbeat sent (%s)", "healthy" if healthy else "FAIL: a worker thread died")
            else:
                log.warning("heartbeat could not be sent (%s); retrying every %d s",
                            error, HEARTBEAT_RETRY_S)
        self.last_ok = ok
        # Failed (e.g. Wi-Fi not up yet right after boot)? Try again soon
        # instead of waiting for the next 5-minute beat.
        if not ok:
            retry = threading.Timer(HEARTBEAT_RETRY_S, self._send, args=(url, healthy))
            retry.daemon = True          # don't keep the program alive on shutdown
            retry.start()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(threadName)s: %(message)s",
                        stream=sys.stdout)  # systemd's journal adds the time
    logging.getLogger("picamera2").setLevel(logging.WARNING)  # only its problems
    log.info("Peephole starting")

    app = QApplication(sys.argv)
    main_thread = MainThread()
    screen = Screen()
    screen.start()  # Spec: display and camera are NEVER on by default (one
                    # short black blink while our window is put up)

    # Crime near home: needs HOME_LAT / HOME_LON in secrets.env (never logged).
    try:
        home = float(os.environ["HOME_LAT"]), float(os.environ["HOME_LON"])
    except (KeyError, ValueError):
        log.warning("crime info off: HOME_LAT / HOME_LON not set in "
                    "~/.config/peephole/secrets.env")
    else:
        screen.crime_watch = crime.CrimeWatch(*home)
        threading.Thread(target=screen.crime_watch.run_forever, name="crime",
                         daemon=True).start()
        log.info("crime info on (within %g mi of home)", crime.RADIUS_MILES)

    # systemctl stop sends SIGTERM -> quit Qt's loop so the cleanup below runs.
    exit_code = {"code": 0}
    stopping = threading.Event()     # set on a normal stop: workers may fail then

    def on_sigterm(*_):
        stopping.set()
        app.quit()
    signal.signal(signal.SIGTERM, on_sigterm)
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    # Python only notices signals when it gets to run; Qt's loop is C++ code.
    # A do-nothing timer hands control back to Python 5x a second.
    tick = QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)

    # Screen guard: the display is never on unless Peephole shows the camera.
    if DISPLAY_GUARD_S:
        guard_timer = QTimer()
        guard_timer.timeout.connect(screen.guard)
        guard_timer.start(DISPLAY_GUARD_S * 1000)
        log.info("screen guard on (checks every %d s)", DISPLAY_GUARD_S)

    def start_worker(name: str, fn, *args) -> threading.Thread:
        """Run fn on a background thread. If it crashes, quit with an error
        code so systemd restarts all of Peephole cleanly."""
        def run():
            try:
                fn(*args)
            except Exception:
                if stopping.is_set():       # pins closed under it while stopping: fine
                    return
                log.exception("%s thread crashed", name)
                exit_code["code"] = 1   # non-zero exit -> systemd restarts us
                main_thread.call(app.quit)
        thread = threading.Thread(target=run, name=name, daemon=True)
        thread.start()
        return thread

    entry = alerts.EntryWatcher()    # door opened: who was at the door before?
    workers = [start_worker("door", door_loop, screen, main_thread)]

    # Telegram alerts (needs TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID in secrets.env)
    telegram = Telegram()
    if telegram.enabled:
        log.info("Telegram alerts on (unfamiliar for %d s -> alert)", alerts.ALERT_AFTER_S)
    else:
        log.warning("Telegram alerts off: token or chat ID missing in secrets.env")
    presence_meter = presence.PresenceMeter()
    log.info("presence check %s", ("on (empty-hallway pictures: %s)"
             % ", ".join(sorted(presence_meter.backgrounds))) if presence_meter.ready else
             "waiting for its first empty-hallway picture (end of the next visit)")
    log.info("light-change check on (picture still < %.1f%% per frame, no face -> "
             "re-learn the hallway after %d s, or %d s if something moved in)",
             alerts.STILL_CHANGE * 100, alerts.STILL_S, alerts.STILL_AFTER_MOVE_S)

    # Learning who gets let in (closet view + face + speech)
    closet = letin.ClosetDetector()
    pending = letin.PendingVisitors()
    if not closet.ready:
        log.warning("let-in learning off: no closet picture yet (run tools/set_closet.py)")
    mic = sound.Mic()          # shared: only one recorder can use the mic
    log.info("let-in learning %s; microphone %s", "on" if closet.ready else "off",
             mic.device or "NOT FOUND (speech and loud noises can't be checked)")
    log.info("abnormal-activity check %s (noise >= %.0f dBFS + outside motion + "
             ">= %.0f%% of the picture changed + unfamiliar face or view covered)", "on" if mic.available else "off",
             alerts.LOUD_DB, alerts.BIG_COVERAGE * 100)

    # Face recognition + Rule 1 (needs the models and the gallery).
    visits = Visits(screen, main_thread, telegram, presence_meter, pending=pending,
                    mic=mic if mic.available else None, entry=entry)
    log.info("door-opened log on (door = picture slides %d+ px, or closet; "
             "Telegram only after an unfamiliar face)", alerts.SWING_PX)
    log.info("covered-camera check on (sharpness < %d or brightness < %d for %d s)",
             alerts.COVER_SHARPNESS, alerts.COVER_DARK, alerts.COVER_S)
    try:
        watcher = faces.FaceWatcher(on_result=visits.add, presence=presence_meter,
                                    closet=closet)
    except Exception as e:
        log.warning("face recognition off (%s): run tools/enroll.py first", e)
    else:
        log.info("face recognition on (%s)", ", ".join(
            f"{n}: {len(v)} photos" for n, v in watcher.gallery.people.items()) or "gallery empty")
        screen.frame_sink = watcher.submit
        workers.append(start_worker("faces", watcher.run_forever))
        # Telegram questions ("Is this X?", "make familiar?") and your answers.
        # Uses the face worker's gallery, so what you teach applies at once.
        if telegram.enabled:
            visits.desk = Desk(telegram, watcher.gallery, pending)
            workers.append(start_worker("telegram", visits.desk.run_forever))
            log.info("Telegram questions on")
    workers.append(start_worker("outside", outside_loop, screen, main_thread, visits))

    heartbeat = Heartbeat(workers)
    heartbeat.beat()                       # one right away at startup
    heartbeat_timer = QTimer()
    heartbeat_timer.timeout.connect(heartbeat.beat)
    heartbeat_timer.start(HEARTBEAT_EVERY_S * 1000)

    app.exec_()                    # main thread: run Qt until we quit

    # Whatever happened, never leave the screen or camera on.
    try:
        screen.off()
    finally:
        screen.close()
    sys.exit(exit_code["code"])


if __name__ == "__main__":
    main()
