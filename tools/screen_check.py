#!/usr/bin/env python3
"""Hardware check: turn the screen + camera on and off a few times,
the same way the door loop does (from a background thread).

Stop the service first:  systemctl --user stop peephole
Run on the Pi:           DISPLAY=:0 QT_QPA_PLATFORM=xcb python3 tools/screen_check.py [cycles]
"""

import logging
import os
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
import peephole  # noqa: E402
from PyQt5.QtWidgets import QApplication  # noqa: E402

cycles = int(sys.argv[1]) if len(sys.argv) > 1 else 3
logging.basicConfig(level=logging.INFO, format="%(threadName)s: %(message)s", stream=sys.stdout)

app = QApplication(sys.argv)
main_thread = peephole.MainThread()
screen = peephole.Screen()
screen.off()
errors = []


def worker():
    try:
        for i in range(cycles):
            main_thread.call(screen.on)
            time.sleep(2)
            awake = peephole.Screen._is_awake()
            main_thread.call(screen.off)
            asleep = not peephole.Screen._is_awake()
            print(f"cycle {i + 1}: awake while on={awake}, asleep after off={asleep}", flush=True)
            if not (awake and asleep):
                errors.append(i + 1)
            time.sleep(1)
    except Exception as e:
        errors.append(repr(e))
    main_thread.call(app.quit)


threading.Thread(target=worker, name="door", daemon=True).start()
app.exec_()
screen.off()
screen.close()
print("errors:", errors or "none")
sys.exit(1 if errors else 0)
