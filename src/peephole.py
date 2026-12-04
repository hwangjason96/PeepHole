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
"""

import json
import logging
import signal
import statistics
import subprocess
import sys
import threading
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice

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


class Screen:
    """The display plus the live camera view on it."""

    def __init__(self):
        self.camera = None  # the running rpicam-hello process, when on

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

    @staticmethod
    def warm_up() -> None:
        """Load the camera software into memory without turning the camera on.
        `--list-cameras` only asks which cameras exist (no streaming), so the
        first real start later doesn't have to read everything from the SD card."""
        start = time.monotonic()
        subprocess.run(["rpicam-hello", "--list-cameras"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("camera software warmed up in %.1f s", time.monotonic() - start)

    def on(self) -> None:
        start = time.monotonic()
        self._display(True)
        awake = time.monotonic()
        # Full-screen live preview until we stop it (-t 0 = run forever).
        # -v 2 makes it print "Viewfinder frame 0" when the first picture shows.
        self.camera = subprocess.Popen(
            ["rpicam-hello", "-t", "0", "--fullscreen", "--info-text", "", "-v", "2"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log.info("SCREEN ON  (display + camera)")
        threading.Thread(target=self._watch_camera, args=(self.camera, start, awake),
                         daemon=True).start()

    @staticmethod
    def _watch_camera(proc, start: float, awake: float) -> None:
        """Runs in the background: log when the first frame appears, then keep
        reading (and throwing away) the output so rpicam-hello never gets stuck
        on a full pipe."""
        for line in proc.stdout:
            if line.startswith("Viewfinder frame 0"):
                now = time.monotonic()
                log.info("camera showing after %.2f s (screen wake %.2f s, camera %.2f s)",
                         now - start, awake - start, now - awake)
        proc.stdout.close()

    def off(self) -> None:
        if self.camera is not None:
            self.camera.terminate()
            try:
                self.camera.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.camera.kill()
            self.camera = None
        self._display(False)
        log.info("SCREEN OFF (display + camera)")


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


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s",
                        stream=sys.stdout)  # systemd's journal adds the time
    log.info("Peephole starting")

    screen = Screen()
    screen.off()  # Spec: display and camera are NEVER on by default.
    screen.warm_up()

    # systemctl stop sends SIGTERM; turn it into a normal exit so `finally` runs.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    inside = DigitalInputDevice(PIR_INSIDE_PIN, pull_up=False)
    sonar = Sonar(SONAR_TRIG_PIN, SONAR_ECHO_PIN)

    try:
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
                    screen.on()
                elif showing and not want:
                    screen.off()
                showing = want
                time.sleep(0.1)  # one reading already takes ~0.2 s
            log.info("no motion and screen off")
    finally:
        screen.off()  # whatever happens, never leave the screen or camera on


if __name__ == "__main__":
    main()
