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

import crime

# ---- Settings (pins match README.md) -----------------------------------
PIR_INSIDE_PIN = 27
SONAR_TRIG_PIN = 23
SONAR_ECHO_PIN = 24
DISPLAY_OUTPUT = "DSI-2"   # the Touch Display 2, as the Pi names it
# The camera is mounted sideways, so we rotate the whole screen while the
# camera is showing. If the picture is upside down, use "normal" instead.
CAMERA_ROTATION = "180"    # wlr-randr transform: normal, 90, 180, 270
DESKTOP_ROTATION = "270"   # the screen's usual landscape rotation

NEAR_CM = 100              # "someone is at the door" if closer than this
NEAR_CONFIRM_S = 0         # must stay near this long before the screen turns on
                           # (0 = right away; 1.0 ignores people walking across)
OFF_DELAY_S = 10           # screen stays on this long after they leave
PIR_WARMUP_S = 60          # motion sensors give false alarms right after power-on
CAMERA_SIZE = (1296, 972)  # preview resolution (a native mode of the OV5647)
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
        self.streaming = False
        self._timing = None
        self.crime_watch = None              # set by main() if home is configured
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

    def _display(self, on: bool) -> None:
        if not self._is_enabled():
            log.warning("display was disabled, enabling it")
            self._wlr("--on")
        if on:
            subprocess.run(["wlopm", "--on", DISPLAY_OUTPUT], check=True)
            self._wlr("--transform", CAMERA_ROTATION)   # turn the picture upright
        else:
            self._wlr("--transform", DESKTOP_ROTATION)  # leave the desktop normal
            subprocess.run(["wlopm", "--off", DISPLAY_OUTPUT], check=True)
        if self._is_awake() != on:
            raise RuntimeError(f"display did not turn {'on' if on else 'off'}")

    def on(self) -> None:
        start = time.monotonic()
        self._display(True)
        awake = time.monotonic()
        self._timing = (start, awake)        # _on_frame logs the first frame
        # Crime info: read from the cache, so this is instant (no internet).
        self.window.top_panel.set_lines(self.crime_watch.lines() if self.crime_watch else [])
        self.window.showFullScreen()
        self.picam2.start()                  # camera starts streaming
        self.streaming = True
        log.info("SCREEN ON  (display + camera)")

    def _on_frame(self, request) -> None:
        """Picamera2 calls this for every frame (on its own thread)."""
        if self._timing is not None:
            start, awake = self._timing
            self._timing = None
            now = time.monotonic()
            log.info("camera showing after %.2f s (screen wake %.2f s, camera %.2f s)",
                     now - start, awake - start, now - awake)

    def off(self) -> None:
        if self.streaming:
            self.window.hide()
            self.picam2.stop()               # camera stops streaming
            self.streaming = False
        self._display(False)
        log.info("SCREEN OFF (display + camera)")

    def close(self) -> None:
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

    def __init__(self):
        super().__init__()
        # BlockingQueuedConnection: queue it for the main thread, then wait.
        self._run.connect(self._execute, Qt.BlockingQueuedConnection)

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


class Heartbeat:
    """Tells Healthchecks.io "Peephole is alive" every HEARTBEAT_EVERY_S.

    If the pings stop (power cut, crash, frozen Pi, no internet), Healthchecks
    notices and alerts you. If the door loop has died, we ping /fail so you
    hear about it right away instead of waiting for the silence."""

    def __init__(self, door_thread: threading.Thread):
        self.url = os.environ.get("HEALTHCHECK_URL", "").strip()
        self.door_thread = door_thread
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
        healthy = self.door_thread.is_alive()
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
                log.info("heartbeat sent (%s)", "healthy" if healthy else "FAIL: door loop died")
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
    screen.off()  # Spec: display and camera are NEVER on by default.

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
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    signal.signal(signal.SIGINT, lambda *_: app.quit())
    # Python only notices signals when it gets to run; Qt's loop is C++ code.
    # A do-nothing timer hands control back to Python 5x a second.
    tick = QTimer()
    tick.timeout.connect(lambda: None)
    tick.start(200)

    def run_door_loop():
        try:
            door_loop(screen, main_thread)
        except Exception:
            log.exception("door loop crashed")
            exit_code["code"] = 1   # non-zero exit -> systemd restarts us
            main_thread.call(app.quit)

    door_thread = threading.Thread(target=run_door_loop, name="door", daemon=True)
    door_thread.start()

    heartbeat = Heartbeat(door_thread)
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
