"""Automatically deliver finished MP4s to YouTube and TikTok through Buffer."""

import argparse
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path

import requests
from dotenv import load_dotenv
from filelock import FileLock, Timeout

import tiktok_upload
import youtube_upload
from publish import require_short, sha256

DATABASE = Path("results/.auto-uploads.sqlite3")
PROVIDERS = {"youtube": youtube_upload.YouTubeUploader, "tiktok": tiktok_upload.TikTokUploader}
REJECTIONS = (youtube_upload.Rejected, tiktok_upload.Rejected)
SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    platform TEXT NOT NULL,
    source TEXT NOT NULL,
    digest TEXT NOT NULL,
    path TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    remote_id TEXT,
    detail TEXT NOT NULL DEFAULT '',
    attempts INTEGER NOT NULL DEFAULT 0,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(platform, source),
    UNIQUE(platform, digest)
)
"""


def enabled_targets():
    return tuple(name for name in PROVIDERS if os.getenv(f"{name.upper()}_UPLOAD") == "1")


@contextmanager
def database():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DATABASE, timeout=15)) as db:
        db.row_factory = sqlite3.Row
        db.execute(SCHEMA)
        db.execute("""CREATE TABLE IF NOT EXISTS approvals (
            delivery_id INTEGER PRIMARY KEY REFERENCES deliveries(id),
            destination TEXT NOT NULL, approved_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        yield db


def validate_video(path):
    if path.suffix.lower() != ".mp4" or not path.is_file() or not path.stat().st_size:
        raise ValueError("Choose a nonempty MP4 file.")
    try:
        require_short(path)
    except SystemExit as exc:
        raise ValueError(str(exc)) from None


def queue_video(path, title, description, targets, source=None, *, hold=None):
    """Atomically record every requested destination before starting network I/O."""
    path = Path(path).resolve()
    validate_video(path)
    digest = sha256(path)
    source = source or digest
    title = " ".join(title.split()).strip()
    if not title:
        raise ValueError("Enter a title for the video.")
    explicit_hold = hold is True
    if hold is None:
        hold = os.getenv("PUBLISH_REVIEW") == "1"
    state = "held" if hold else "queued"
    with database() as db, db:
        for name in targets:
            db.execute(
                """INSERT INTO deliveries(platform,source,digest,path,title,description,state)
                   VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
                (name, source, digest, str(path), title, description, state),
            )
            row = db.execute(
                """SELECT id, state, digest, path, attempts FROM deliveries
                   WHERE platform=? AND (source=? OR digest=?) ORDER BY id LIMIT 1""",
                (name, source, digest),
            ).fetchone()
            if row["digest"] != digest:
                raise ValueError(f"{name} already has a different render for source {source}.")
            if explicit_hold and row["state"] != "held":
                if row["state"] != "queued" or row["attempts"] != 0:
                    raise ValueError(f"{name} job {row['id']} already entered delivery ({row['state']}).")
                db.execute("UPDATE deliveries SET state='held' WHERE id=?", (row["id"],))
                db.execute("DELETE FROM approvals WHERE delivery_id=?", (row["id"],))
            if row["state"] in {"held", "queued"} and not Path(row["path"]).exists():
                db.execute("UPDATE deliveries SET path=? WHERE id=?", (str(path), row["id"]))
            print(f"{name} job {row['id']} · {'held' if explicit_hold else row['state']} · {path.name}")
    return digest


def queue_render(path, post, background, targets):
    credit = background["video"][2]
    source = post["thread_id"]
    description = f"Source: https://www.reddit.com/comments/{source}/\nBackground: {credit}"
    return queue_video(path, post["thread_title"], description, targets, source)


def _record(db, job, state, detail="", remote_id=None):
    with db:
        db.execute(
            """UPDATE deliveries SET state=?, detail=?, remote_id=COALESCE(?,remote_id),
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            (state, detail, remote_id, job["id"]),
        )
    print(f"{job['platform']} job {job['id']} · {state} · {detail}")


def _error(exc):
    # Transport errors can contain an authorization URL or a signed session URL.
    if isinstance(exc, requests.RequestException) or type(exc).__module__.startswith("google."):
        return type(exc).__name__ + " while contacting the provider. Check connectivity and authorization."
    return str(exc)[:400]


def _send(db, job, client):
    approval = db.execute("SELECT destination FROM approvals WHERE delivery_id=?",
                          (job["id"],)).fetchone()
    if approval and approval["destination"] != client.destination_key:
        _record(db, job, "held", "Destination or visibility changed. Review this delivery again.")
        return
    path = Path(job["path"])
    try:
        validate_video(path)
        if sha256(path) != job["digest"]:
            raise ValueError("MP4 changed since it was queued. Restore the original file.")
    except (OSError, ValueError) as exc:
        _record(db, job, "failed", _error(exc))
        return

    def before_publish():
        # Commit uncertainty first. A kill or lost response must never replay a post.
        _record(db, job, "review", "Submission started. Verify with the provider if interrupted.")

    with db:
        db.execute("UPDATE deliveries SET attempts=attempts+1 WHERE id=?", (job["id"],))
    try:
        remote_id = client.upload(path, job["title"], job["description"], before_publish)
        if not remote_id:
            raise RuntimeError("No receipt returned. Verify the post on the provider.")
    except REJECTIONS as exc:
        _record(db, job, "failed", _error(exc))
        return
    except Exception as exc:
        state = db.execute("SELECT state FROM deliveries WHERE id=?", (job["id"],)).fetchone()[0]
        if state == "queued" and job["attempts"] >= 2:
            state = "failed"
        _record(db, job, state, _error(exc))
        return
    _record(db, job, "processing", f"Received provider ID {remote_id}", remote_id)


def _poll(db, job, client):
    try:
        status, detail = client.status(job["remote_id"])
        state = {"published": "confirmed", "pending": "processing", "failed": "failed"}[status]
    except Exception as exc:
        state, detail = "processing", _error(exc)
    _record(db, job, state, detail)


def check_accounts(targets, clients=None):
    connected = {}
    for name in targets:
        try:
            client = clients[name] if clients is not None else PROVIDERS[name]()
            identity = client.validate()
            print(f"{name} connected · {identity}")
            connected[name] = client
        except Exception as exc:
            print(f"{name} unavailable · {_error(exc)}", file=sys.stderr)
    return connected


def _jobs(db, targets, digest=None):
    return [
        row for row in db.execute("SELECT * FROM deliveries ORDER BY id")
        if row["platform"] in targets and (digest is None or row["digest"] == digest)
    ]


def process(targets, *, clients=None, wait=0, digest=None, limit=None):
    """Drain once, then poll receipts only. A pending receipt never triggers another upload."""
    with database() as db, FileLock(str(DATABASE) + ".lock", timeout=0):
        jobs = _jobs(db, targets, digest)
        active_states = {"processing"} if limit == 0 else {"queued", "processing"}
        active = {j["platform"] for j in jobs if j["state"] in active_states}
        ready = check_accounts([p for p in targets if p in active], clients)
        sent = dict.fromkeys(targets, 0)
        for job in jobs:
            if job["state"] == "queued" and job["platform"] in ready:
                platform = job["platform"]
                if limit is None or sent[platform] < limit:
                    _send(db, job, ready[platform])
                    sent[platform] += 1

        deadline = time.monotonic() + wait
        while True:
            for job in _jobs(db, targets, digest):
                if job["state"] == "processing" and job["platform"] in ready:
                    _poll(db, job, ready[job["platform"]])
            jobs = _jobs(db, targets, digest)
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not any(
                j["state"] == "processing" and j["platform"] in ready for j in jobs
            ):
                break
            time.sleep(min(10, remaining))

        if any(j["state"] in {"failed", "review", "queued"} for j in jobs):
            return 1
        return 2 if any(j["state"] in {"held", "processing"} for j in jobs) else 0


def resolve(target, identifier, remote_id):
    if target == "both":
        raise ValueError("Choose --to youtube or --to tiktok for a single job.")
    with database() as db, FileLock(str(DATABASE) + ".lock", timeout=0), db:
        job = db.execute(
            "SELECT * FROM deliveries WHERE platform=? AND source=?", (target, identifier)
        ).fetchone()
        if job is None or job["state"] not in {"review", "failed"}:
            raise ValueError("Use a source ID in review or failed state from the list command.")
        db.execute(
            """UPDATE deliveries SET state=?, remote_id=?, attempts=0, detail='',
               updated=CURRENT_TIMESTAMP WHERE id=?""",
            ("processing" if remote_id else "queued", remote_id, job["id"]),
        )


def cli(argv=None):
    load_dotenv(".env", interpolate=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", choices=["both", *PROVIDERS], default="both")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="Verify connected channels without uploading")
    commands.add_parser("list", help="Show local receipts and outstanding work")
    add = commands.add_parser("upload", help="Send one finished MP4 now")
    add.add_argument("file", type=Path)
    add.add_argument("--title")
    add.add_argument("--description", default="")
    pending = commands.add_parser("pending", help="Retry queued uploads and check processing")
    pace = pending.add_mutually_exclusive_group()
    pace.add_argument("--limit", type=int, help="Maximum new submissions per destination")
    pace.add_argument("--poll-only", dest="limit", action="store_const", const=0,
                      help="Check receipts without submitting queued files")
    for sub in (add, pending):
        sub.add_argument("--wait", type=int, default=0, help="Seconds to wait for processing")
    retry = commands.add_parser("retry", help="Requeue after checking the provider for duplicates")
    retry.add_argument("source")
    reconcile = commands.add_parser("resolve", help="Track an existing submission instead of resending")
    reconcile.add_argument("source")
    reconcile.add_argument("remote_id")
    args = parser.parse_args(argv)
    if getattr(args, "limit", None) is not None and args.limit < 0:
        parser.error("--limit must be zero or positive.")
    targets = tuple(PROVIDERS) if args.to == "both" else (args.to,)
    try:
        if args.command == "check":
            return int(len(check_accounts(targets)) != len(targets))
        if args.command == "list":
            with database() as db:
                for row in _jobs(db, targets):
                    print(row["updated"], row["platform"], row["source"], row["state"],
                          row["remote_id"] or "-", row["detail"])
            return 0
        if args.command in ("retry", "resolve"):
            resolve(args.to, args.source, getattr(args, "remote_id", None))
            return 0
        digest = None
        if args.command == "upload":
            digest = queue_video(args.file, args.title or args.file.stem, args.description, targets)
        return process(targets, wait=args.wait, digest=digest, limit=getattr(args, "limit", None))
    except Timeout:
        print("Another worker is already processing the queue.", file=sys.stderr)
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(_error(exc), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(cli())
