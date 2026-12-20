"""Exercise the production renderer with generated media, without logging into Reddit."""

import json
import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from autopublish import process, queue_render
from tests.local_platforms import LocalPlatforms
from utils import settings
from video_creation import final_video

ROOT = Path(__file__).resolve().parents[1]


def generate(output, source):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i", source, str(output)],
        check=True,
        timeout=30,
    )


class RenderTest(unittest.TestCase):
    def test_render_and_queue_two_deliveries(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(temp.name)
        shutil.copytree(ROOT / "fonts", "fonts")
        post = {"thread_id": "test123", "thread_title": "What made your day?"}
        background = {"video": ("", "test.mp4", "local test pattern")}
        assets = Path("assets/temp") / post["thread_id"]
        (assets / "png").mkdir(parents=True)
        (assets / "mp3").mkdir()
        shutil.copy(ROOT / "assets/title_template.png", "assets/")
        history = Path("video_creation/data/videos.json")
        history.parent.mkdir(parents=True)
        history.write_text("[]")
        generate(assets / "background.mp4", "testsrc2=size=640x384:rate=24:duration=4")
        generate(assets / "mp3/title.mp3", "sine=frequency=440:duration=1")
        generate(assets / "mp3/0.mp3", "sine=frequency=660:duration=2.5")
        card = Image.new("RGB", (320, 130), "white")
        ImageDraw.Draw(card).text((20, 60), "A good cup of coffee.", fill="black")
        card.save(assets / "png/comment_0.png")
        config = {
            "reddit": {"thread": {"subreddit": "AskReddit", "post_lang": ""}},
            "settings": {
                "resolution_w": 360,
                "resolution_h": 640,
                "opacity": 1.0,
                "storymode": False,
                "channel_name": "Test",
                "background": {
                    "enable_extra_audio": False,
                    "background_audio_volume": 0,
                    "background_thumbnail": False,
                },
            },
        }
        with patch.object(settings, "config", config), patch.object(
            final_video, "VIDEO_ENCODER", "libx264"
        ):
            result = final_video.make_final_video(1, 4, post, background)

        self.assertFalse(assets.exists())
        self.assertIn(post["thread_id"], result.name)
        self.assertEqual(json.loads(history.read_text())[0]["filename"], result.name)
        info = json.loads(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(result)],
                timeout=30,
            )
        )
        streams = {stream["codec_type"]: stream for stream in info["streams"]}
        video = streams["video"]
        self.assertEqual((video["width"], video["height"]), (360, 640))
        self.assertEqual(video["codec_name"], "h264")
        self.assertEqual(streams["audio"]["codec_name"], "aac")
        self.assertGreater(float(streams["audio"]["duration"]), 3)
        self.assertGreater(float(video["duration"]), 3)

        targets = ("youtube", "tiktok")
        queue_render(result, post, background, targets=targets)
        with closing(sqlite3.connect("results/.auto-uploads.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0], 2)

        with LocalPlatforms() as api:
            self.assertEqual(process(targets, clients=api.clients()), 0)
            self.assertEqual(api.youtube_files, [result.read_bytes()])
            self.assertEqual(api.tiktok_files, api.youtube_files)
            self.assertEqual(len(api.posts), 1)
