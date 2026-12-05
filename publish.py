"""Queue reviewed videos and upload them with the YouTube Data API."""

import argparse
import hashlib
import json
import math
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path


SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
SCHEMA = """
CREATE TABLE IF NOT EXISTS youtube_jobs (
    id INTEGER PRIMARY KEY,
    digest TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    made_for_kids INTEGER NOT NULL,
    publish_at TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'queued',
    video_id TEXT
)
"""


def timestamp(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use an ISO 8601 timestamp with a UTC offset.") from exc
    if date.utcoffset() is None:
        raise argparse.ArgumentTypeError("Add a UTC offset such as -06:00.")
    return date.astimezone(timezone.utc).isoformat(timespec="seconds")


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def require_short(path):
    try:
        result = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "V:0",
                "-show_entries",
                "stream=width,height,sample_aspect_ratio:stream_side_data=rotation:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, check=True, timeout=30,
        )
        info = json.loads(result.stdout)
        stream = info["streams"][0]
        width, height = stream["width"], stream["height"]
        duration = float(info["format"]["duration"])
        ratio = stream.get("sample_aspect_ratio")
        aspect = Fraction(width, height)
        if ratio not in (None, "N/A", "0:1"):
            aspect *= Fraction(ratio.replace(":", "/"))
        rotation = next(
            (int(item["rotation"]) for item in stream.get("side_data_list", [])
             if "rotation" in item),
            0,
        )
        if rotation % 180 == 90:
            aspect = 1 / aspect
        if width <= 0 or height <= 0 or aspect <= 0 or not math.isfinite(duration) or duration <= 0:
            raise ValueError("Invalid video metadata")
    except FileNotFoundError:
        raise SystemExit("Install FFmpeg and reopen the terminal so ffprobe is available.") from None
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, TypeError, ValueError,
            ZeroDivisionError):
        raise SystemExit("Could not read the MP4 dimensions or duration with ffprobe.") from None

    if aspect > 1 or duration > 180:
        raise SystemExit(
            f"YouTube Shorts only: use a square or vertical MP4 up to 3 minutes "
            f"(found {width}×{height}, rotation {rotation}°, {duration:.1f} seconds)."
        )


def enqueue(db, args):
    path = args.file.resolve()
    if not path.is_file() or path.suffix.lower() != ".mp4" or not path.stat().st_size:
        raise SystemExit("Choose a nonempty MP4 file.")
    require_short(path)
    if not args.title.strip() or len(args.title) > 100 or len(args.description.encode()) > 5000:
        raise SystemExit("Use a title of 1–100 characters and a description of up to 5,000 bytes.")
    if args.publish_at <= datetime.now(timezone.utc).isoformat(timespec="seconds"):
        raise SystemExit("Choose a future publish time.")
    try:
        with db:
            job = db.execute(
                """INSERT INTO youtube_jobs
                   (digest, path, title, description, made_for_kids, publish_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (sha256(path), str(path), args.title, args.description,
                 args.made_for_kids == "yes", args.publish_at),
            )
    except sqlite3.IntegrityError as exc:
        raise SystemExit("That video or publish time is already in the queue.") from exc
    print(f"Queued YouTube job {job.lastrowid} for {args.publish_at}.")


def upload_next(db, args):
    now = datetime.now(timezone.utc)
    earliest = (now + timedelta(minutes=15)).isoformat(timespec="seconds")
    latest = (now + timedelta(days=2)).isoformat(timespec="seconds")
    job = db.execute(
        """SELECT * FROM youtube_jobs WHERE state = 'queued'
           AND publish_at BETWEEN ? AND ? ORDER BY publish_at LIMIT 1""",
        (earliest, latest),
    ).fetchone()
    if not job:
        print("No eligible jobs. Uploads open two days before the slot and close 15 minutes before it.")
        return

    path = Path(job["path"])
    if not path.is_file() or sha256(path) != job["digest"]:
        raise SystemExit(f"Job {job['id']} no longer matches the queued MP4.")
    require_short(path)
    if not args.upload:
        print(f"Dry run. Would upload job {job['id']} for {job['publish_at']}.")
        return
    if args.token is None:
        raise SystemExit("Supply --token with the path to your authorized Google OAuth token.")

    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    credentials = Credentials.from_authorized_user_file(str(args.token), SCOPES)
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    request = youtube.videos().insert(
        part="snippet,status",
        body={
            "snippet": {"title": job["title"], "description": job["description"]},
            "status": {
                "privacyStatus": "private",
                "publishAt": job["publish_at"],
                "selfDeclaredMadeForKids": bool(job["made_for_kids"]),
            },
        },
        media_body=MediaFileUpload(str(path), mimetype="video/mp4",
                                  chunksize=8 * 1024 * 1024, resumable=True),
        notifySubscribers=False,
    )
    with db:
        claimed = db.execute(
            "UPDATE youtube_jobs SET state = 'uploading' WHERE id = ? AND state = 'queued'",
            (job["id"],),
        ).rowcount
    if not claimed:
        return

    # If the worker loses the response, the remote upload may have succeeded.
    # Leave the job claimed for reconciliation in YouTube Studio.
    response = None
    while response is None:
        _, response = request.next_chunk(num_retries=3)
    with db:
        db.execute(
            "UPDATE youtube_jobs SET state = 'scheduled', video_id = ? WHERE id = ?",
            (response["id"], job["id"]),
        )
    print(f"Scheduled YouTube job {job['id']} as video {response['id']}.")


def authorize(args):
    from google_auth_oauthlib.flow import InstalledAppFlow

    if args.token.exists():
        raise SystemExit("Choose a new token path or use the existing token.")
    flow = InstalledAppFlow.from_client_secrets_file(str(args.client_secrets), SCOPES)
    credentials = flow.run_local_server(port=0)
    fd = os.open(args.token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as token:
        token.write(credentials.to_json())
    print("Saved the authorized user token.")


def resolve(db, args):
    with db:
        count = db.execute(
            """UPDATE youtube_jobs SET state = ?, video_id = ?
               WHERE id = ? AND state = 'uploading'""",
            ("queued" if args.requeue else "scheduled", args.video_id, args.job_id),
        ).rowcount
    if not count:
        raise SystemExit("That job is not awaiting upload reconciliation.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, help="Persistent SQLite queue path.")
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add", help="Queue a reviewed MP4.")
    add.add_argument("file", type=Path)
    add.add_argument("--title", required=True)
    add.add_argument("--description", default="")
    add.add_argument("--made-for-kids", choices=("yes", "no"), required=True)
    add.add_argument("--publish-at", type=timestamp, required=True)
    run = commands.add_parser("run", help="Process the next eligible job.")
    run.add_argument("--upload", action="store_true", help="Upload and schedule public release.")
    run.add_argument("--token", type=Path, help="Authorized user OAuth token JSON path.")
    commands.add_parser("list", help="Show queue status and YouTube video IDs.")
    reconcile = commands.add_parser("resolve", help="Reconcile an interrupted upload after checking Studio.")
    reconcile.add_argument("job_id", type=int)
    resolution = reconcile.add_mutually_exclusive_group(required=True)
    resolution.add_argument("--video-id", help="Existing video ID confirmed in YouTube Studio.")
    resolution.add_argument("--requeue", action="store_true",
                            help="Use only after verifying the upload did not reach YouTube.")
    auth = commands.add_parser("authorize", help="Connect a YouTube channel via a browser.")
    auth.add_argument("--client-secrets", type=Path, required=True)
    auth.add_argument("--token", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "authorize":
        authorize(args)
        return
    if args.db is None:
        parser.error("--db is required for queue commands")
    with closing(sqlite3.connect(args.db)) as db:
        db.row_factory = sqlite3.Row
        db.execute(SCHEMA)
        if args.command == "add":
            enqueue(db, args)
        elif args.command == "run":
            upload_next(db, args)
        elif args.command == "resolve":
            resolve(db, args)
        else:
            for job in db.execute("SELECT * FROM youtube_jobs ORDER BY publish_at"):
                print(job["id"], job["state"], job["publish_at"], job["video_id"] or "-", job["title"])


if __name__ == "__main__":
    main()
