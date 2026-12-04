#!/usr/bin/env python3
"""Peephole: the program that runs from boot.

Rule 2 (this version):
  inside motion (GPIO 27) AND someone closer than 100 cm (sonar)
  -> turn the display on and show the outside camera.
  Nobody there for OFF_DELAY_S seconds -> camera and display off again.

The display and camera are OFF by default. The sonar is only used
after the inside motion sensor fires, so at rest the program sleeps.
"""

import logging
import signal
import statistics
import subprocess
import sys
import time

from gpiozero import DigitalInputDevice, DigitalOutputDevice

# ---- Settings (pins match README.md) -----------------------------------
PIR_INSIDE_PIN = 27
SONAR_TRIG_PIN = 23
SONAR_ECHO_PIN = 24
DISPLAY_OUTPUT = "DSI-2"   # the Touch Display 2, as the Pi names it

NEAR_CM = 100              # "someone is at the door" if closer than this
CONFIRM_WINDOW_S = 5       # after motion, how long to look for someone near
OFF_DELAY_S = 15           # screen stays on this long after they leave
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

    @staticmethod
    def _display(on: bool) -> None:
        subprocess.run(["wlr-randr", "--output", DISPLAY_OUTPUT,
                        "--on" if on else "--off"], check=True)

    def on(self) -> None:
        self._display(True)
        # Full-screen live preview until we stop it (-t 0 = run forever).
        self.camera = subprocess.Popen(
            ["rpicam-hello", "-t", "0", "--fullscreen", "--info-text", ""],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log.info("SCREEN ON  (display + camera)")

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


def someone_near(sonar: Sonar) -> bool:
    d = sonar.distance_cm()
    log.info("distance: %s", "nothing in range" if d is None else f"{d:.0f} cm")
    return d is not None and d < NEAR_CM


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

            # CHECK: is someone actually standing at the door?
            deadline = time.monotonic() + CONFIRM_WINDOW_S
            while time.monotonic() < deadline:
                if someone_near(sonar):
                    break
                time.sleep(0.2)
            else:
                log.info("no one near, back to idle")
                inside.wait_for_inactive()  # don't re-trigger on the same motion
                continue

            # ACTIVE: show outside until nobody has been around for OFF_DELAY_S.
            screen.on()
            last_seen = time.monotonic()
            while time.monotonic() - last_seen < OFF_DELAY_S:
                if inside.is_active or someone_near(sonar):
                    last_seen = time.monotonic()
                time.sleep(0.5)
            screen.off()
    finally:
        screen.off()  # whatever happens, never leave the screen or camera on


if __name__ == "__main__":
    main()
