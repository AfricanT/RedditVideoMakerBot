"""Upload local MP4s with the YouTube Data API's resumable protocol."""

import argparse
import os
import re
import sys
import time
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

import requests


SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
)
GOOGLE_API = "https://www.googleapis.com"
REAUTHORIZE = "Run python youtube_upload.py authorize youtube-client-secrets.json."


class Rejected(Exception):
    """YouTube explicitly rejected this upload before accepting it."""


def token_path() -> Path:
    return Path(os.environ.get("YOUTUBE_TOKEN_FILE", ".youtube-token.json")).expanduser()


def authorize(client_secrets: str) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    token = token_path()
    if token.exists():
        raise FileExistsError(f"Move {token} aside before authorizing a different account.")
    flow = InstalledAppFlow.from_client_secrets_file(client_secrets, SCOPES)
    credentials = flow.run_local_server(
        host="127.0.0.1", port=0, access_type="offline", prompt="consent", timeout_seconds=300
    )
    if not credentials.refresh_token or not credentials.has_scopes(SCOPES):
        raise RuntimeError("Grant YouTube upload and read access for unattended operation.")
    token.parent.mkdir(parents=True, exist_ok=True)
    payload = credentials.to_json()
    with os.fdopen(os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
        output.write(payload)
    print(f"Saved authorization to {token}.")


def _authorized_session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials

    token = token_path()
    if not token.is_file():
        raise RuntimeError(f"Missing YouTube authorization. {REAUTHORIZE}")
    try:
        credentials = Credentials.from_authorized_user_file(str(token))
    except ValueError:
        raise RuntimeError(f"Invalid YouTube token. Move {token} aside. {REAUTHORIZE}") from None
    if not credentials.refresh_token or not credentials.has_scopes(SCOPES):
        raise RuntimeError(
            f"YouTube needs upload and read access. Move {token} aside. {REAUTHORIZE}"
        )
    return AuthorizedSession(credentials)


def _check_response(response, *, definitive=False):
    """Report API error codes without logging signed session URLs or access tokens."""
    if 200 <= response.status_code < 300:
        return
    message = f"YouTube HTTP {response.status_code}"
    try:
        reason = response.json()["error"]["errors"][0]["reason"]
        if isinstance(reason, str) and re.fullmatch(r"[a-zA-Z0-9_.-]+", reason):
            message += f" ({reason})"
    except (ValueError, KeyError, IndexError, TypeError):
        pass
    if definitive and 400 <= response.status_code < 500:
        raise Rejected(message)
    raise RuntimeError(message)


def video_snippet(title, description):
    clean = str.maketrans("", "", "<>")
    return {
        "title": " ".join(title.translate(clean).split())[:100].strip(),
        "description": description.translate(clean)[:5000],
        "categoryId": "22",
    }


class YouTubeUploader:
    def __init__(self, *, session=None, base_url=GOOGLE_API, privacy=None, chunk_size=8 * 1024**2):
        self.privacy = privacy or os.getenv("YOUTUBE_PRIVACY", "private")
        if self.privacy not in {"private", "unlisted", "public"}:
            raise ValueError("YOUTUBE_PRIVACY must be private, unlisted or public.")
        if chunk_size <= 0 or chunk_size % (256 * 1024):
            raise ValueError("Use an upload chunk size that is a positive multiple of 256 KiB.")
        self.chunk_size = chunk_size
        self.base_url = base_url.rstrip("/")
        if session is None and self.base_url != GOOGLE_API:
            raise ValueError("Google credentials can only be sent to the YouTube API.")
        self.session = session if session is not None else _authorized_session()

    def _get(self, resource, **params):
        response = self.session.get(
            f"{self.base_url}/youtube/v3/{resource}",
            params=params, timeout=(10, 30), allow_redirects=False,
        )
        _check_response(response)
        return response.json()["items"]

    def validate(self) -> str:
        channels = self._get("channels", part="snippet", mine="true")
        if not channels:
            raise RuntimeError("The authorized Google account has no YouTube channel.")
        channel = channels[0]
        self.destination_key = f"youtube/{channel['id']}/{self.privacy}"
        return f"{channel['snippet']['title']} ({channel['id']}) · {self.privacy}"

    def upload(self, path: Path, title: str, description: str, before_publish: Callable[[], None]) -> str:
        snippet = video_snippet(title, description)
        size = path.stat().st_size
        if not snippet["title"] or not size:
            raise ValueError("YouTube requires a title and a nonempty video.")
        response = self.session.post(
            f"{self.base_url}/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": "snippet,status"},
            json={
                "snippet": snippet,
                "status": {"privacyStatus": self.privacy},
            },
            headers={"X-Upload-Content-Type": "video/mp4", "X-Upload-Content-Length": str(size)},
            timeout=(10, 45), allow_redirects=False,
        )
        _check_response(response, definitive=True)
        location = urljoin(self.base_url, response.headers["Location"])
        if urlsplit(location)[:2] != urlsplit(self.base_url)[:2]:
            raise RuntimeError("Unexpected YouTube upload session origin.")
        with path.open("rb") as video:
            before_publish()
            return self._send(video, location, size)

    def _send(self, video, location, size):
        offset = 0
        retries = 0
        probe = False
        while True:
            if probe:
                # Query the server offset before retransmitting any unconfirmed bytes.
                data = b""
                content_range = f"bytes */{size}"
            else:
                video.seek(offset)
                data = video.read(min(self.chunk_size, size - offset))
                if not data:
                    raise RuntimeError("The local video changed during upload.")
                content_range = f"bytes {offset}-{offset + len(data) - 1}/{size}"
            try:
                response = self.session.put(
                    location, data=data, allow_redirects=False, timeout=(10, 120),
                    headers={"Content-Type": "video/mp4", "Content-Range": content_range},
                )
            except requests.RequestException:
                response = None
            if response is None or response.status_code in {408, 429, 500, 502, 503, 504}:
                retries += 1
                if retries > 3:
                    raise RuntimeError("YouTube upload interrupted. Check YouTube Studio.")
                delay = response.headers.get("Retry-After", "") if response is not None else ""
                time.sleep(min(60, int(delay)) if delay.isdigit() else 2 ** (retries - 1))
                probe = True
                continue
            if response.status_code == 308:
                confirmed = response.headers.get("Range", "")
                match = re.fullmatch(r"bytes=0-(\d+)", confirmed)
                if confirmed and not match:
                    raise RuntimeError("Invalid YouTube upload range.")
                next_offset = int(match[1]) + 1 if match else 0
                if next_offset < offset or next_offset >= size or (not probe and next_offset == offset):
                    raise RuntimeError("YouTube did not confirm upload progress.")
                if next_offset > offset:
                    retries = 0
                offset = next_offset
                probe = False
                continue
            _check_response(response, definitive=not probe)
            video_id = response.json().get("id")
            if not isinstance(video_id, str) or not video_id:
                raise RuntimeError("YouTube returned no video ID. Check YouTube Studio.")
            return video_id

    def status(self, video_id: str) -> tuple[str, str]:
        items = self._get("videos", part="status", id=video_id)
        if not items:
            return "pending", "YouTube has not returned a processing status yet."
        status = items[0]["status"]
        state = status["uploadStatus"]
        if state in {"failed", "rejected", "deleted"}:
            reason = status.get("failureReason") or status.get("rejectionReason") or state
            return "failed", f"YouTube {state} ({reason})"
        if state != "processed":
            return "pending", f"YouTube {state}"
        actual = status["privacyStatus"]
        detail = f"https://youtu.be/{video_id} ({actual})"
        if actual != self.privacy:
            detail += f" — requested {self.privacy}, verify visibility in YouTube Studio"
        return "published", detail


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    auth = commands.add_parser("authorize", help="Connect your YouTube channel")
    auth.add_argument("client_secrets")
    commands.add_parser("check", help="Verify channel identity and configured visibility")
    commands.add_parser("pending", help="Send queued videos and check submitted uploads")
    retry = commands.add_parser("retry", help="Requeue a video after checking YouTube Studio")
    retry.add_argument("post_id")
    args = parser.parse_args()
    from dotenv import load_dotenv

    load_dotenv('.env', interpolate=False)
    if args.command in {"pending", "retry"}:
        from autopublish import cli

        return cli(["--to", "youtube", *sys.argv[1:]])
    if args.command == "authorize":
        authorize(args.client_secrets)
    print(YouTubeUploader().validate())
    return 0


if __name__ == "__main__":
    sys.exit(main())
