"""Loopback HTTP peers for the production YouTube and Buffer clients."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import requests

from tiktok_upload import TikTokUploader
from youtube_upload import YouTubeUploader


class LocalPlatforms(ThreadingHTTPServer):
    interrupt_youtube = lose_buffer_response = reject_buffer = processing = False

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        self.youtube_files = []
        self.youtube_metadata = []
        self.tiktok_files = []
        self.posts = []
        self.uploads = {}
        self.youtube_probes = 0
        self.youtube_offsets = []
        self.tiktok_offsets = []
        self.worker = Thread(target=self.serve_forever, args=(0.02,), daemon=True)
        self.env = patch.dict(os.environ, {
            "BUFFER_API_KEY": "test-key", "BUFFER_ORGANIZATION_ID": "test-org",
            "BUFFER_TIKTOK_CHANNEL_ID": "test-channel", "no_proxy": "127.0.0.1",
            "NETRC": os.devnull,
        })

    def __enter__(self):
        self.env.start()
        self.worker.start()
        return self

    def __exit__(self, *args):
        self.shutdown()
        self.worker.join()
        self.env.stop()
        super().__exit__(*args)

    def clients(self):
        session = requests.Session()
        session.trust_env = False
        session.headers["Authorization"] = "Bearer test-youtube"
        return {
            "youtube": YouTubeUploader(
                session=session, base_url=self.url, privacy="private", chunk_size=256 * 1024
            ),
            "tiktok": TikTokUploader(
                api_url=self.url + "/graphql", upload_url=self.url + "/uploads",
                chunk_size=64 * 1024,
            ),
        }


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, body=None, **headers):
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, str(value))
        self.end_headers()
        if body is not None:
            self.wfile.write(json.dumps(body).encode())

    def read(self):
        return self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/youtube/v3/channels":
            item = {"id": "test-youtube", "snippet": {"title": "Local test"}}
        elif url.path == "/youtube/v3/videos":
            video_id = parse_qs(url.query)["id"][0]
            index = int(video_id.removeprefix("youtube-")) - 1
            if not 0 <= index < len(self.server.youtube_files):
                return self.reply(200, {"items": []})
            item = {"id": video_id, "status": {
                "uploadStatus": "uploaded" if self.server.processing else "processed",
                "privacyStatus": self.server.youtube_metadata[index]["status"]["privacyStatus"],
            }}
        else:
            return self.reply(404)
        self.reply(200, {"items": [item]})

    def do_POST(self):
        api = self.server
        data = self.read()
        if urlsplit(self.path).path == "/upload/youtube/v3/videos":
            api.youtube_metadata.append(json.loads(data))
            location = f"/session/{len(api.youtube_metadata)}"
            api.uploads[location] = (int(self.headers["X-Upload-Content-Length"]), bytearray())
            return self.reply(200, Location=location)
        if self.headers.get("Authorization") != "Bearer test-key":
            return self.reply(401)
        if self.path == "/uploads":
            size = int(self.headers["Upload-Length"])
            if data and len(data) == size:
                return self.finish_asset(data, 201)
            location = f"/uploads/{len(api.uploads)}"
            api.uploads[location] = (size, bytearray())
            return self.reply(201, Location=location)
        if self.path != "/graphql":
            return self.reply(404)
        request = json.loads(data)
        query, variables = request["query"], request["variables"]
        if "ValidateChannel" in query:
            result = {"channels": [{
                "id": "test-channel", "name": "Local test", "service": "tiktok",
                "isDisconnected": False, "isLocked": False,
            }]}
        elif "CreatePost" in query:
            if api.reject_buffer:
                return self.reply(200, {"data": {"createPost": {"message": "Rejected by test"}}})
            api.posts.append(variables["input"])
            if api.lose_buffer_response:
                return self.reply(503)
            result = {"createPost": {"post": {"id": f"buffer-{len(api.posts)}"}}}
        elif "GetPost" in query:
            identifier = variables["id"]
            index = int(identifier.removeprefix("buffer-")) - 1
            if not 0 <= index < len(api.posts):
                return self.reply(200, {"data": {"post": None}})
            post = api.posts[index]
            result = {"post": {
                "id": identifier, "channelId": post["channelId"],
                "status": "sending" if api.processing else "sent",
                "schedulingType": post["schedulingType"], "externalLink": None,
            }}
        else:
            return self.reply(400)
        self.reply(200, {"data": result})

    def do_PUT(self):
        api = self.server
        size, received = api.uploads[self.path]
        content_range = self.headers["Content-Range"]
        data = self.read()
        if content_range == f"bytes */{size}" and not data:
            api.youtube_probes += 1
        else:
            offset = len(received)
            if content_range != f"bytes {offset}-{offset + len(data) - 1}/{size}":
                return self.reply(400)
            api.youtube_offsets.append(offset)
            if api.interrupt_youtube:
                api.interrupt_youtube = False
                received.extend(data[:len(data) // 2])
                return self.reply(503, **{"Retry-After": "0"})
            received.extend(data)
        if len(received) < size:
            headers = {"Range": f"bytes=0-{len(received) - 1}"} if received else {}
            return self.reply(308, **headers)
        api.youtube_files.append(bytes(received))
        self.reply(201, {"id": f"youtube-{len(api.youtube_files)}"})

    def finish_asset(self, data, code):
        self.server.tiktok_files.append(bytes(data))
        self.reply(code, {"id": f"asset-{len(self.server.tiktok_files)}", "status": "ready"})

    def do_PATCH(self):
        size, received = self.server.uploads[self.path]
        offset = int(self.headers["Upload-Offset"])
        if offset != len(received) or self.headers.get("Tus-Resumable") != "1.0.0":
            return self.reply(409)
        self.server.tiktok_offsets.append(offset)
        received.extend(self.read())
        if len(received) == size:
            return self.finish_asset(received, 200)
        self.reply(204, **{"Upload-Offset": len(received)})
