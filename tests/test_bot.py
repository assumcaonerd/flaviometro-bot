"""Regression tests without network access or a real Telegram token."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlparse


DATA = tempfile.TemporaryDirectory()
telegram = types.ModuleType("telebot")
telegram.apihelper = types.SimpleNamespace(get_updates=Mock())
telegram_types = types.ModuleType("telebot.types")
telegram_types.InputMediaPhoto = Mock()
telegram_types.InputMediaVideo = Mock()
client = Mock()
for name in ("message_handler", "channel_post_handler", "my_chat_member_handler", "callback_query_handler"):
    getattr(client, name).side_effect = lambda *a, **k: lambda fn: fn
telegram.TeleBot = Mock(return_value=client)
requests = types.ModuleType("requests")
requests.utils = types.SimpleNamespace(urlparse=urlparse)
requests.get = Mock(side_effect=AssertionError("Unexpected network request"))
spec = importlib.util.spec_from_file_location("flaviobot", Path(__file__).resolve().parents[1] / "bot.py")
app = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {"telebot": telegram, "telebot.types": telegram_types, "requests": requests}), \
        patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "123:test-only", "DATA_DIR": DATA.name}):
    spec.loader.exec_module(app)


class CaptionTests(unittest.TestCase):
    def test_gallery_dl_directory_and_media_records(self):
        payload = [[2, {"category": "instagram"}],
                   [3, "https://example.com/photo.jpg", {"description": "Foto com texto 📷"}]]
        self.assertEqual(app.caption_from_metadata(payload), "Foto com texto 📷")

    def test_gallery_dl_twitter_content(self):
        self.assertEqual(app.caption_from_metadata([[2, {"content": "Texto do post"}]]), "Texto do post")

    def test_album_text_takes_precedence_over_album_title(self):
        payload = {"title": "Álbum", "entries": [{"description": "Texto completo"}]}
        self.assertEqual(app.caption_from_metadata(payload), "Texto completo")

    def test_preserves_literal_text_and_line_breaks(self):
        self.assertEqual(app.caption_from_metadata({"caption": "A &amp; B\n2 < 3 > 1\n<nome>"}),
                         "A & B\n2 < 3 > 1\n<nome>")

    def test_does_not_extract_author_bio(self):
        self.assertEqual(app.caption_from_metadata({"author": {"description": "Biografia"}}), "")

    def test_cache_avoids_network(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(app.subprocess, "run") as run:
            Path(directory, "post.info.json").write_text(json.dumps({"caption": "Texto salvo"}))
            self.assertEqual(app.fetch_post_caption("instagram", "https://example.com", directory), "Texto salvo")
            run.assert_not_called()

    def test_gallery_dl_fallback(self):
        results = [types.SimpleNamespace(returncode=1, stdout=""),
                   types.SimpleNamespace(returncode=0, stdout=json.dumps([[2, {"caption": "Legenda da foto"}]]))]
        with patch.object(app.subprocess, "run", side_effect=results):
            self.assertEqual(app.fetch_post_caption("instagram", "https://example.com"), "Legenda da foto")

    def test_login_page_is_not_sent_as_caption(self):
        failure = types.SimpleNamespace(returncode=1, stdout="")
        response = Mock(text='<meta property="og:description" content="Entre no Facebook para continuar"><meta property="og:title" content="Facebook">')
        with patch.object(app.subprocess, "run", return_value=failure), patch.object(app.requests, "get", return_value=response):
            self.assertEqual(app.fetch_post_caption("facebook", "https://example.com"), "")

    def test_long_unicode_caption_is_complete_and_within_limit(self):
        caption = "🙂" * 5000 + "\nTexto com espaços e <sinais>. " * 100
        receiver = Mock()
        with patch.object(app, "bot", receiver):
            app.send_post_caption(1, caption, 2)
        messages = [call.args[1] for call in receiver.send_message.call_args_list]
        self.assertTrue(all(len(text.encode("utf-16-le")) // 2 <= 4000 for text in messages))
        self.assertEqual("".join(messages).removeprefix("📝 Texto da publicação:\n"), caption)

    def test_caption_retries_transient_send_failure(self):
        receiver = Mock()
        receiver.send_message.side_effect = [RuntimeError("temporary"), None]
        with patch.object(app, "bot", receiver), patch.object(app.time, "sleep"):
            app.send_post_caption(1, "Texto", 2)
        self.assertEqual(receiver.send_message.call_count, 2)

    def test_download_commands_keep_metadata(self):
        result = types.SimpleNamespace(stdout="", stderr="")
        with patch.object(app.subprocess, "run", return_value=result) as run:
            app.run_ytdlp("facebook", "https://example.com", "/tmp/job")
            self.assertIn("--write-info-json", run.call_args.args[0])
            self.assertIn("--impersonate", run.call_args.args[0])
            app.run_gallerydl("instagram", "https://example.com", "/tmp/job")
            self.assertIn("--write-info-json", run.call_args.args[0])

    def test_youtube_metadata_uses_javascript_runtime(self):
        result = types.SimpleNamespace(returncode=0, stdout='{"description": "Video"}')
        with patch.object(app.subprocess, "run", return_value=result) as run:
            self.assertEqual(app.fetch_post_caption("youtube", "https://example.com"), "Video")
            self.assertIn("--no-playlist", run.call_args.args[0])
            self.assertIn("bun", run.call_args.args[0])

    def test_media_is_delivered_before_caption_and_subtitle_lookups(self):
        for extension in (".mp4", ".jpg"):
            with self.subTest(extension=extension):
                folder = Path(app.OUT) / "instagram" / ("job" + extension)
                folder.mkdir(parents=True)
                media = folder / ("item" + extension)
                media.write_bytes(b"test")
                events = []
                message = types.SimpleNamespace(chat=types.SimpleNamespace(id=1, type="private"),
                                                from_user=types.SimpleNamespace(id=1), message_id=2,
                                                text="https://instagram.com/p/example/", caption=None)
                with patch.object(app, "authorized", return_value=True), \
                        patch.object(app, "fetch_with_subs", return_value=("instagram", [str(media)], [])) as fetch, \
                        patch.object(app, "prepare", return_value=([("video" if extension == ".mp4" else "photo", str(media))], [])), \
                        patch.object(app, "send_items", side_effect=lambda *a: events.append("media")), \
                        patch.object(app, "fetch_post_caption", side_effect=lambda *a: events.append("caption") or "Texto"), \
                        patch.object(app, "send_post_caption"), \
                        patch.object(app, "fetch_subs", side_effect=lambda *a: events.append("subs") or []):
                    app.handle(message)
                self.assertEqual(events, ["media", "caption", "subs"] if extension == ".mp4" else ["media", "caption"])
                self.assertFalse(fetch.call_args.kwargs["include_subs"])
                self.assertFalse(folder.exists())


def tearDownModule():
    DATA.cleanup()


if __name__ == "__main__":
    unittest.main()
