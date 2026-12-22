"""An engine that answers aei and then hangs, for test_aei.py."""

import os
import signal
import sys
import time

signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stdin.readline()
print(f"protocol-version 1\nid pid {os.getpid()}\naeiok", flush=True)
end = time.time() + 120  # in case a test fails to stop it
while time.time() < end:
    time.sleep(1)
