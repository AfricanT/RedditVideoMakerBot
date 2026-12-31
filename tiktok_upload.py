"""Publish videos through Buffer's automatic TikTok integration."""

import base64
import os
from pathlib import Path
from typing import Callable
from urllib.parse import urljoin, urlsplit

import requests


class Rejected(Exception):
    """Buffer definitively rejected the request without creating a post."""


def caption_text(title, description):
    # TikTok limits video captions to 2,200 UTF-16 code units.
    caption = f"{title}\n\n{description}".strip()
    return caption.encode("utf-16-le")[:4400].decode("utf-16-le", errors="ignore")


class TikTokUploader:
    def __init__(
        self,
        *,
        api_url="https://api.buffer.com",
        upload_url="https://uploads.buffer.com/uploads",
        chunk_size=48 * 1024 * 1024,
    ):
        self.api_url = api_url
        self.upload_url = upload_url
        self.chunk_size = chunk_size
        self.organization = os.getenv("BUFFER_ORGANIZATION_ID", "").strip()
        self.channel = os.getenv("BUFFER_TIKTOK_CHANNEL_ID", "").strip()
        self.key = os.getenv("BUFFER_API_KEY", "").strip()
        if not (self.key and self.organization and self.channel):
            raise ValueError(
                "Set BUFFER_API_KEY, BUFFER_ORGANIZATION_ID and BUFFER_TIKTOK_CHANNEL_ID."
            )

    def _request(self, method, url, *, headers=None, creating=False, **kwargs):
        auth = {"Authorization": f"Bearer {self.key}"}
        try:
            response = requests.request(
                method, url, headers={**auth, **(headers or {})}, **kwargs,
                timeout=(10, 240), allow_redirects=False,
            )
        except requests.RequestException as exc:
            # A tus session URL may contain private data. Never log it.
            raise RuntimeError(f"Buffer connection failed ({type(exc).__name__}).") from None
        code = response.status_code
        if not 200 <= code < 300:
            message = f"Buffer returned HTTP {code}."
            if code in (401, 403):
                message += " Check your API key and its scopes."
            if creating and code in (400, 401, 403, 413, 422, 429):
                raise Rejected(message)
            raise RuntimeError(message)
        return response

    def _graphql(self, query, variables, *, creating=False):
        response = self._request(
            "POST", self.api_url, json={"query": query, "variables": variables}, creating=creating
        ).json()
        if response.get("errors"):
            # Execution errors can occur after a mutation has already taken effect.
            raise RuntimeError("Buffer reported a GraphQL error. Check permissions and post status.")
        return response["data"]

    def validate(self) -> str:
        data = self._graphql(
            """query ValidateChannel($org: OrganizationId!) {
              channels(input: {organizationId: $org}) {
                id service name isDisconnected isLocked
              }
            }""",
            {"org": self.organization},
        )
        for channel in data["channels"]:
            if channel["id"] == self.channel and channel["service"] == "tiktok":
                if channel["isDisconnected"] or channel["isLocked"]:
                    raise ValueError("Reconnect or unlock the selected TikTok channel in Buffer.")
                self.destination_key = f"tiktok/{self.organization}/{self.channel}"
                return f"{channel['name']} ({self.channel}) · audience set by TikTok/Buffer"
        raise ValueError("The selected Buffer organization has no matching TikTok channel.")

    def _upload_asset(self, path: Path) -> str:
        size = path.stat().st_size
        if not 0 < size <= 1024**3:
            raise ValueError("Buffer accepts videos from 1 byte through 1 GiB.")
        metadata = {"filename": path.name, "organizationId": self.organization}
        headers = {
            "Tus-Resumable": "1.0.0",
            "Upload-Length": str(size),
            "Upload-Metadata": ",".join(
                f"{key} {base64.b64encode(value.encode()).decode()}"
                for key, value in metadata.items()
            ),
        }
        binary = {"Content-Type": "application/offset+octet-stream"}
        with path.open("rb") as stream:
            if size <= self.chunk_size:
                response = self._request(
                    "POST", self.upload_url, data=stream, headers={**headers, **binary}
                )
            else:
                response = self._request("POST", self.upload_url, headers=headers)
                location = urljoin(self.upload_url, response.headers["Location"])
                # Only share the bearer token with the original upload service.
                if urlsplit(location)[:2] != urlsplit(self.upload_url)[:2]:
                    raise RuntimeError("Buffer returned an unexpected upload host.")
                for offset in range(0, size, self.chunk_size):
                    chunk = stream.read(min(self.chunk_size, size - offset))
                    if not chunk:
                        raise RuntimeError("Video changed during upload.")
                    response = self._request(
                        "PATCH", location, data=chunk,
                        headers={**binary, "Tus-Resumable": "1.0.0", "Upload-Offset": str(offset)},
                    )
                    expected = offset + len(chunk)
                    if int(response.headers.get("Upload-Offset", expected)) != expected:
                        raise RuntimeError("Buffer acknowledged an unexpected byte offset.")
        asset = response.json()
        if asset.get("status") != "ready" or not asset.get("id"):
            raise RuntimeError("Buffer has not confirmed that the video asset is ready.")
        return asset["id"]

    def upload(
        self, path: Path, title: str, description: str, before_publish: Callable[[], None]
    ) -> str:
        asset_id = self._upload_asset(Path(path))
        fields = {
            "channelId": self.channel,
            "mode": "shareNow",
            "schedulingType": "automatic",
            "text": caption_text(title, description),
            "assets": [{"video": {"id": asset_id}}],
            "metadata": {"tiktok": {"isAiGenerated": True}},
        }
        before_publish()
        result = self._graphql(
            """mutation CreatePost($input: CreatePostInput!) {
              createPost(input: $input) {
                ... on PostActionSuccess { post { id } }
                ... on MutationError { message }
              }
            }""",
            {"input": fields},
            creating=True,
        )["createPost"]
        if "message" in result:
            raise Rejected(self._detail(result["message"]))
        identifier = result["post"]["id"]
        if not identifier:
            raise RuntimeError("Buffer did not return a post ID. Check Buffer before retrying.")
        return identifier

    def _detail(self, message: str) -> str:
        clean = " ".join(message.replace(self.key, "[redacted]").split())
        return clean[:300]

    def status(self, post_id: str) -> tuple[str, str]:
        post = self._graphql(
            """query GetPost($id: PostId!) {
              post(input: {id: $id}) {
                id channelId status schedulingType externalLink error { message }
              }
            }""",
            {"id": post_id},
        )["post"]
        if not post or post["id"] != post_id or post["channelId"] != self.channel:
            raise RuntimeError("Buffer did not return the requested post on this TikTok channel.")
        state = post["status"]
        if state == "error":
            reason = (post.get("error") or {}).get("message") or "TikTok publishing failed."
            return "failed", self._detail(reason)
        if post.get("schedulingType") == "notification":
            return "failed", "Buffer set a manual reminder. Check the TikTok channel in Buffer."
        if state == "sent" and post.get("schedulingType") == "automatic":
            link = post.get("externalLink") or ""
            url = urlsplit(link)
            if url.scheme == "https" and url.hostname in ("tiktok.com", "www.tiktok.com"):
                return "published", f"https://{url.hostname}{url.path}"
            return "published", "Buffer confirmed automatic delivery to TikTok."
        return "pending", f"Buffer status: {self._detail(state)}"


if __name__ == "__main__":
    import sys

    from autopublish import cli

    raise SystemExit(cli(["--to", "tiktok", *sys.argv[1:]]))
