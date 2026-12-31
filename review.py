"""Stage, inspect and approve the exact video and destinations before delivery."""

import argparse
import html
import os
import sys
from pathlib import Path
from string import Template
from urllib.parse import quote

from dotenv import load_dotenv
from filelock import FileLock, Timeout

import autopublish as uploads
from publish import sha256
from tiktok_upload import caption_text
from youtube_upload import video_snippet


def rows_for(db, identifier, targets):
    matches = [r for r in db.execute(
        "SELECT * FROM deliveries WHERE digest=? OR source=? ORDER BY id", (identifier, identifier)
    ) if r["platform"] in targets]
    if not matches:
        raise ValueError("No matching delivery. Use python review.py list to find its source or digest.")
    if len({r["digest"] for r in matches}) > 1:
        raise ValueError("Multiple versions match this source. Use the full video digest.")
    return matches


def checked_file(row):
    path = Path(row["path"])
    uploads.validate_video(path)
    if sha256(path) != row["digest"]:
        raise ValueError("The video file has changed. Restore the reviewed file before approval.")
    return path


def formatted_fields(job):
    if job["platform"] == "youtube":
        data = video_snippet(job["title"], job["description"])
        return [("Title", data["title"]), ("Description", data["description"])]
    return [("Caption", caption_text(job["title"], job["description"]))]


def preview(db, identifier, targets, output):
    rows = rows_for(db, identifier, targets)
    media = checked_file(rows[0])
    escape = html.escape
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.suffix.lower() != ".html" or output == media:
        raise ValueError("Choose an .html output file.")
    try:
        src = quote(Path(os.path.relpath(media, output.parent)).as_posix(), safe="/")
    except ValueError:  # Separate Windows drives cannot share a relative path.
        src = media.as_uri()
    cards = []
    for job in rows:
        fields = "".join(f"<dt>{label}</dt><dd>{escape(value or '—')}</dd>"
                         for label, value in formatted_fields(job))
        saved = db.execute("SELECT destination FROM approvals WHERE delivery_id=?",
                           (job["id"],)).fetchone()
        account = (saved[0] if saved else "Checked when you approve")
        network = "YouTube" if job["platform"] == "youtube" else "TikTok"
        cards.append(f"<section><h2>{network}</h2><dl>{fields}<dt>Destination</dt>"
                     f"<dd>{escape(account)}</dd><dt>Delivery status</dt>"
                     f"<dd>{escape(job['state'])}</dd></dl></section>")
    template = Path(__file__).with_name("review_template.html").read_text(encoding="utf-8")
    # Substitution happens once so user text can contain template delimiters.
    output.write_text(Template(template).substitute(
        title=escape(rows[0]["title"]), video=escape(src, quote=True), cards="".join(cards),
        digest=escape(rows[0]["digest"]), source=escape(rows[0]["source"]),
    ), encoding="utf-8")
    print(f"Open {output} to play the MP4 and read its outgoing captions.")
    return output


def decide(db, identifier, targets, action, *, clients=None, confirm=input, title=None, description=None):
    rows = rows_for(db, identifier, targets)
    if any(row["state"] != "held" for row in rows):
        raise ValueError("Select only held destinations. Use --to youtube or --to tiktok if needed.")
    if action == "edit" and title is None and description is None:
        raise ValueError("Provide --title or --description for the edit.")
    if title is not None:
        title = " ".join(title.split())
        if not title:
            raise ValueError("The title cannot be empty.")
    if action == "approve":
        checked_file(rows[0])
        identities = {}
        for job in rows:
            name = job["platform"]
            client = clients[name] if clients is not None else uploads.PROVIDERS[name]()
            identity = client.validate()
            identities[name] = client.destination_key
            fields = formatted_fields(job)
            if not fields[0][1]:
                raise ValueError(f"{name} requires a nonempty title or caption.")
            print(f"\n{name} · {identity}")
            for label, value in fields:
                print(f"{label}: {value}")
        print(f"\nFile: {rows[0]['path']}\nSHA-256: {rows[0]['digest']}")
        if confirm("Type approve to release this video to these destinations: ").strip() != "approve":
            print("Approval cancelled. The deliveries are still held.")
            return False
        checked_file(rows[0])
    with db:
        for job in rows:
            if action == "approve":
                db.execute("INSERT OR REPLACE INTO approvals(delivery_id,destination) VALUES (?,?)",
                           (job["id"], identities[job["platform"]]))
                state = "queued"
            else:
                db.execute("DELETE FROM approvals WHERE delivery_id=?", (job["id"],))
                state = "declined" if action == "decline" else "held"
            db.execute("""UPDATE deliveries SET title=COALESCE(?,title), description=COALESCE(?,description),
                       state=?, detail='', updated=CURRENT_TIMESTAMP WHERE id=?""",
                       (title, description, state, job["id"]))
    print(f"{len(rows)} delivery record(s) now {state}.")
    return True


def main(argv=None):
    load_dotenv(".env", interpolate=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--to", choices=("both", *uploads.PROVIDERS), default="both")
    sub = parser.add_subparsers(dest="action", required=True)
    draft = sub.add_parser("draft", help="Put an MP4 on hold and create its local playback page")
    draft.add_argument("file", type=Path)
    draft.add_argument("--source", help="Reddit thread ID, if available")
    draft.add_argument("--title", required=True)
    draft.add_argument("--description", default="")
    sub.add_parser("list", help="List held videos and their source IDs")
    for action in ("preview", "edit", "approve", "decline"):
        item = sub.add_parser(action)
        item.add_argument("identifier", help="Source ID or full video SHA-256")
        if action == "preview":
            item.add_argument("--out", type=Path)
        if action == "edit":
            item.add_argument("--title")
            item.add_argument("--description")
        if action == "approve":
            item.add_argument("--send-now", action="store_true",
                              help="Deliver the approved clip immediately, ahead of its queue slot")
    args = parser.parse_args(argv)
    targets = tuple(uploads.PROVIDERS) if args.to == "both" else (args.to,)
    try:
        # Opening the database first also creates its parent directory on a fresh setup.
        with uploads.database() as db, FileLock(str(uploads.DATABASE) + ".lock", timeout=5):
            if args.action == "list":
                for row in db.execute("SELECT * FROM deliveries WHERE state='held' ORDER BY id"):
                    if row["platform"] in targets:
                        print(row["source"], row["platform"], row["title"], sep=" · ")
                return 0
            if args.action == "draft":
                args.identifier = uploads.queue_video(args.file, args.title, args.description,
                                                      targets, source=args.source, hold=True)
                print(f"Review ID: {args.identifier}")
            rows = rows_for(db, args.identifier, targets)
            digest = rows[0]["digest"]
            if args.action in {"draft", "preview"}:
                output = getattr(args, "out", None) or Path("results/reviews") / (digest + ".html")
                preview(db, args.identifier, targets, output)
                return 0
            approved = decide(db, args.identifier, targets, args.action,
                              title=getattr(args, "title", None), description=getattr(args, "description", None))
        if approved and getattr(args, "send_now", False):
            return uploads.process(targets, digest=digest, wait=120)
        return 0
    except (Timeout, EOFError):
        print("Review unavailable or interrupted. Reopen the review and try again.", file=sys.stderr)
    except Exception as exc:
        print(uploads._error(exc), file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
