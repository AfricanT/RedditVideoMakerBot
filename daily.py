"""Run one video per scheduled local minute and check pending uploads between renders."""

import argparse
import os
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ROOT = Path(__file__).resolve().parent
DEFAULT_TIMES = "09:00,12:00,15:00,18:00,21:00"


def parse_times(value):
    try:
        times = [datetime.strptime(t.strip(), "%H:%M").strftime("%H:%M") for t in value.split(",")]
    except ValueError:
        raise argparse.ArgumentTypeError("Use comma-separated 24-hour times, e.g. 09:00,18:30.") from None
    if len(set(times)) != len(times):
        raise argparse.ArgumentTypeError("Each time must be unique.")
    return sorted(times)


@contextmanager
def schedule_db(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0, isolation_level=None)) as db:
        # Exclusive mode retains the lock across commits and releases it on process exit.
        db.execute("PRAGMA locking_mode=EXCLUSIVE")
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            raise SystemExit(f"Cannot lock the daily schedule. Is another copy running? {error}") from None
        db.execute("CREATE TABLE IF NOT EXISTS slots (minute TEXT PRIMARY KEY)")
        db.execute("COMMIT")
        yield db


def run_job(*args, timeout):
    try:
        subprocess.run(
            [sys.executable, *args], cwd=ROOT, env={**os.environ, "RVM_SINGLE_RENDER": "1"},
            stdin=subprocess.DEVNULL, timeout=timeout, check=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"{args[0]} failed. Daily scheduling will continue. {error}", file=sys.stderr, flush=True)


def render_due(db, now, times):
    # Real wall-clock readings skip nonexistent minutes at spring DST transitions.
    # Omitting the UTC offset makes a repeated fall-back minute a single slot.
    if now.strftime("%H:%M") in times:
        minute = now.strftime("%Y-%m-%d %H:%M")
        claimed = db.execute("INSERT OR IGNORE INTO slots VALUES (?)", (minute,)).rowcount
        if claimed:
            print(f"Starting one render at {minute}", flush=True)
            run_job("main.py", timeout=3600)


def run_schedule(db, times, timezone, target):
    next_check = 0
    while True:
        render_due(db, datetime.now(timezone), times)
        if time.monotonic() >= next_check:
            run_job("autopublish.py", "--to", target, "pending", timeout=240)
            next_check = time.monotonic() + 300
        time.sleep(10)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--times", type=parse_times, default=DEFAULT_TIMES, help=DEFAULT_TIMES)
    parser.add_argument("--timezone", help="IANA name, e.g. America/Chicago. Defaults to host time.")
    parser.add_argument("--dry-run", action="store_true", help="List wall-clock slots and exit.")
    args = parser.parse_args(argv)
    try:
        timezone = ZoneInfo(args.timezone) if args.timezone else None
    except (ZoneInfoNotFoundError, ValueError):
        parser.error("Choose an installed IANA time zone or omit --timezone to use host time.")
    print(f"Daily schedule ({args.timezone or 'host local time'}): {', '.join(args.times)}", flush=True)
    if args.dry_run:
        return

    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    from autopublish import enabled_targets

    targets = enabled_targets()
    if not targets:
        parser.error("Enable YOUTUBE_UPLOAD=1 or TIKTOK_UPLOAD=1 in .env before starting daily uploads.")
    target = "both" if len(targets) == 2 else targets[0]
    with schedule_db(ROOT / "results" / ".daily.sqlite3") as db:
        try:
            run_schedule(db, args.times, timezone, target)
        except KeyboardInterrupt:
            print("Daily schedule stopped.")


if __name__ == "__main__":
    main()
