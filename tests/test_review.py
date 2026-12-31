"""Human review and failure recovery, through the real queue and HTTP clients."""

import os
import shutil
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import autopublish as uploads
import review
from tests.local_platforms import LocalPlatforms

TARGETS = ("youtube", "tiktok")


class ReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.media = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.media.cleanup)
        cls.clip = Path(cls.media.name) / "original.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-f", "lavfi", "-i",
                        "color=c=navy:s=180x320:r=12:d=1", "-c:v", "libx264",
                        "-pix_fmt", "yuv420p", str(cls.clip)], check=True, timeout=30)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.video = self.root / "Today's clip #1.mp4"
        shutil.copyfile(self.clip, self.video)
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(uploads, "DATABASE", self.root / "deliveries.db"))
        stack.enter_context(patch.dict(os.environ, {"PUBLISH_REVIEW": "1"}))
        stack.enter_context(redirect_stdout(StringIO()))
        stack.enter_context(redirect_stderr(StringIO()))

    def draft(self):
        return uploads.queue_video(self.video, "A question?", "<Library> & reader", TARGETS, "post1")

    def states(self):
        with uploads.database() as db:
            return dict(db.execute("SELECT platform,state FROM deliveries"))

    def decide(self, api, action="approve", **kwargs):
        with uploads.database() as db:
            return review.decide(db, "post1", TARGETS, action, clients=api.clients(),
                                 confirm=lambda _: "approve", **kwargs)

    def test_review_render_edit_approve_and_confirm_separately(self):
        digest = self.draft()
        with uploads.database() as db:
            page = review.preview(db, "post1", TARGETS, self.root / "views" / "video.html")
            text = page.read_text(encoding="utf-8")
            self.assertIn("%23", text)
            self.assertIn("&lt;Library&gt; &amp; reader", text)
            self.assertIn(digest, text)
        with LocalPlatforms() as api:
            self.assertEqual(uploads.process(TARGETS, clients=api.clients()), 2)
            self.assertEqual(api.posts, [])
            self.assertEqual(api.youtube_metadata, [])
            self.decide(api, action="edit", title="A better question?")
            self.assertTrue(self.decide(api))
            self.assertEqual(self.states(), dict.fromkeys(TARGETS, "queued"))
            self.assertEqual(uploads.process(TARGETS, clients=api.clients()), 0)
            self.assertEqual(self.states(), dict.fromkeys(TARGETS, "confirmed"))
            self.assertEqual(api.youtube_files, [self.video.read_bytes()])
            self.assertEqual(api.tiktok_files, api.youtube_files)
            self.assertEqual(api.youtube_metadata[0]["snippet"]["title"], "A better question?")
            self.assertIn("A better question?", api.posts[0]["text"])
            self.assertEqual(uploads.process(TARGETS, clients=api.clients()), 0)
            self.assertEqual(len(api.posts), 1)

    def test_account_or_visibility_change_reholds_affected_delivery(self):
        self.draft()
        with LocalPlatforms() as api:
            self.decide(api)
            clients = api.clients()
            clients["youtube"].privacy = "public"
            self.assertEqual(uploads.process(TARGETS, clients=clients), 2)
            self.assertEqual(self.states(), {"youtube": "held", "tiktok": "confirmed"})
            self.assertEqual(api.youtube_metadata, [])
            self.assertEqual(len(api.posts), 1)

    def test_cancel_decline_and_modified_file(self):
        self.draft()
        with LocalPlatforms() as api, uploads.database() as db:
            self.assertFalse(review.decide(db, "post1", TARGETS, "approve", clients=api.clients(),
                                           confirm=lambda _: ""))
            self.video.write_bytes(self.video.read_bytes() + b"changed")
            with self.assertRaisesRegex(ValueError, "changed"):
                self.decide(api)
            self.decide(api, action="decline")
            uploads.process(TARGETS, clients=api.clients())
            self.assertEqual(api.posts, [])
            self.assertEqual(self.states(), dict.fromkeys(TARGETS, "declined"))

    def test_lost_response_then_resolve_leaves_one_remote_post(self):
        self.draft()
        with LocalPlatforms() as api:
            self.decide(api)
            api.lose_buffer_response = True
            self.assertEqual(uploads.process(TARGETS, clients=api.clients()), 1)
            self.assertEqual(self.states(), {"youtube": "confirmed", "tiktok": "review"})
            uploads.process(TARGETS, clients=api.clients())
            self.assertEqual(len(api.posts), 1)
            uploads.resolve("tiktok", "post1", "buffer-1")
            self.assertEqual(uploads.process(TARGETS, clients=api.clients(), limit=0), 0)
            self.assertEqual(len(api.posts), 1)

    def test_poll_only_and_slot_cap_apply_to_each_platform(self):
        for number in range(5):
            video = self.root / f"clip-{number}.mp4"
            # Legal MP4 free-space box gives each fixture a distinct digest.
            video.write_bytes(self.video.read_bytes() + bytes.fromhex("0000000966726565") + bytes([number]))
            uploads.queue_video(video, f"Post {number}", "", TARGETS, f"p{number}", hold=False)
        with LocalPlatforms() as api:
            uploads.process(TARGETS, clients=api.clients(), limit=0)
            self.assertEqual(len(api.posts), 0)
            for count in range(1, 6):
                uploads.process(TARGETS, clients=api.clients(), limit=1)
                self.assertEqual((len(api.youtube_files), len(api.posts)), (count, count))
            with uploads.database() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM deliveries WHERE state='confirmed'").fetchone()[0], 10)
            self.assertEqual(api.youtube_files, api.tiktok_files)
            self.assertEqual(len(set(api.youtube_files)), 5)

