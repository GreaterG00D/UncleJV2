import sys
from pathlib import Path

HALT_FILE = Path("/var/lock/trading_halt")


def check():
    if HALT_FILE.exists():
        print(f"[KILL SWITCH] Halt file found at {HALT_FILE}. Exiting.")
        sys.exit(1)


if __name__ == "__main__":
    check()
    print("Kill switch: clear.")
