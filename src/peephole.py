#!/usr/bin/env python3
"""Peephole: the program that runs from boot.

Step 1 (this version): start at boot, make sure the display is OFF,
then wait. The motion/distance logic gets added in the next step.
"""

import logging
import signal
import subprocess
import sys

DISPLAY_OUTPUT = "DSI-2"  # the Touch Display 2, as the Pi names it

log = logging.getLogger("peephole")


def set_display(on: bool) -> None:
    """Turn the Touch Display 2 on or off (asks the desktop, labwc, to do it)."""
    state = "--on" if on else "--off"
    subprocess.run(["wlr-randr", "--output", DISPLAY_OUTPUT, state], check=True)
    log.info("display %s", "ON" if on else "OFF")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(message)s",  # systemd's journal adds the time
        stream=sys.stdout,
    )
    log.info("Peephole starting")

    # Spec: the display is NEVER on by default.
    set_display(False)

    # Stop cleanly when systemd asks us to (systemctl stop / shutdown).
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    log.info("idle, waiting for sensors (not wired into the code yet)")
    signal.pause()  # sleep without using CPU until a signal arrives


if __name__ == "__main__":
    main()
