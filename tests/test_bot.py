"""Regression tests without network access or a real Telegram token."""
import importlib.util
import json
import os
import shutil
import subprocess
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
telegram_types.WebAppInfo = Mock()
telegram_types.InlineKeyboardButton = Mock()
telegram_types.InlineKeyboardMarkup = Mock()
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
        response = Mock(text='<meta property="og:description" content="Entre no Facebook para continuar"><meta property="og:title" content="Facebook">',
                        is_redirect=False, status_code=200)
        with patch.object(app.subprocess, "run", return_value=failure), patch.object(app.requests, "get", return_value=response),                 patch.object(app, "is_safe_url", return_value=True):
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


class SecurityTests(unittest.TestCase):
    def private_message(self, uid=999):
        return types.SimpleNamespace(chat=types.SimpleNamespace(id=uid, type="private"),
                                     from_user=types.SimpleNamespace(id=uid, username="x"),
                                     message_id=1, text="oi", caption=None)

    def test_first_user_never_becomes_owner(self):
        receiver = Mock()
        with patch.object(app, "OWNER_ID", None), patch.object(app, "bot", receiver):
            self.assertFalse(app.authorized(self.private_message()))
            self.assertIsNone(app.load_acl()["owner"])
        self.assertFalse(Path(app.ACL).exists() and json.loads(Path(app.ACL).read_text()).get("owner") == 999)

    def test_owner_from_configuration(self):
        with patch.object(app, "OWNER_ID", 42):
            self.assertTrue(app.is_owner(42))
            self.assertFalse(app.is_owner(43))
            self.assertTrue(app.authorized(self.private_message(42)))

    def test_unknown_channel_is_not_served(self):
        msg = types.SimpleNamespace(chat=types.SimpleNamespace(id=-100999, type="channel", title="Outro"),
                                    from_user=None, message_id=1, text="https://x.com/a/status/1", caption=None)
        with patch.object(app, "bot", Mock()):
            self.assertFalse(app.authorized(msg))

    def test_official_channel_is_served(self):
        cid = app.load_chan()["id"]
        msg = types.SimpleNamespace(chat=types.SimpleNamespace(id=cid, type="channel", title="Flaviometro"),
                                    from_user=None, message_id=1, text="https://x.com/a/status/1", caption=None)
        with patch.object(app, "bot", Mock()):
            self.assertTrue(app.authorized(msg))

    def test_internal_addresses_are_blocked(self):
        for url in ("http://127.0.0.1/", "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/",
                    "file:///etc/passwd", "http://[::1]/", "gopher://example.com/"):
            with self.subTest(url=url):
                self.assertFalse(app.is_safe_url(url))

    def test_detect_requires_http(self):
        self.assertIsNone(app.detect("file://instagram.com/p/x"))
        self.assertEqual(app.detect("https://www.facebook.com/watch?v=1"), "facebook")
        self.assertEqual(app.detect("https://web.facebook.com/reel/1"), "facebook")


class IphoneTests(unittest.TestCase):
    def test_compatibility_rules(self):
        good = {"format": "mov,mp4,m4a", "vcodec": "h264", "pix_fmt": "yuv420p", "acodec": "aac", "width": 720, "height": 1280}
        self.assertTrue(app.ios_compatible(good, "a.mp4"))
        for change in ({"vcodec": "vp9"}, {"vcodec": "av1"}, {"acodec": "opus"}, {"pix_fmt": "yuv444p"}, {"width": 721}):
            with self.subTest(change=change):
                self.assertFalse(app.ios_compatible(dict(good, **change), "a.mp4"))
        self.assertFalse(app.ios_compatible(good, "a.webm"))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg ausente")
    def test_webm_is_converted_to_iphone_mp4(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "v.webm")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=321x241:rate=25:duration=2",
                            "-f", "lavfi", "-i", "sine=duration=2", "-c:v", "libvpx-vp9", "-c:a", "libopus", src], check=True)
            out = app.normalize_video(src)
            info = app.probe(out)
            self.assertTrue(app.ios_compatible(info, out), info)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg ausente")
    def test_compatible_mp4_is_kept_without_reencoding(self):
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "v.mp4")
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=1",
                            "-f", "lavfi", "-i", "sine=duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", src], check=True)
            with patch.object(app, "_encode") as encode:
                out = app.normalize_video(src)
            encode.assert_not_called()
            self.assertTrue(app.ios_compatible(app.probe(out), out))


class UploadTests(unittest.TestCase):
    def setUp(self):
        self.bot = Mock()
        self.bot.get_file.return_value = types.SimpleNamespace(file_size=10, file_path="file")
        self.bot.download_file.return_value = b"video"
        self.msg = types.SimpleNamespace(
            chat=types.SimpleNamespace(type="private", id=23), message_id=7,
            content_type="video", video=types.SimpleNamespace(file_size=10, file_id="abc"))
        self.enterContext(patch.object(app, "bot", self.bot))
        self.auth = self.enterContext(patch.object(app, "authorized", return_value=True))

    def test_audio_routing(self):
        for kind in ("audio", "voice"):
            self.msg.content_type = kind
            self.assertTrue(app.private_audio(self.msg))
            self.msg.chat.type = "group"
            self.assertFalse(app.private_audio(self.msg))
            self.msg.chat.type = "private"
        self.msg.content_type = "document"
        self.msg.document = types.SimpleNamespace(mime_type=None, file_name="gravacao.M4A")
        self.assertTrue(app.private_audio(self.msg))
        self.msg.document.file_name = "foto.jpg"
        self.assertFalse(app.private_audio(self.msg))
        self.msg.document.mime_type = "audio/ogg"
        self.assertTrue(app.private_audio(self.msg))

    def test_voice_privacy_limit_and_silence(self):
        self.msg.content_type = "voice"
        self.msg.voice = self.msg.video
        self.auth.return_value = False
        app.handle_upload(self.msg)
        self.bot.get_file.assert_not_called()
        self.auth.return_value = True
        self.bot.get_file.return_value.file_size = app.UPLOAD_LIMIT + 1
        app.handle_upload(self.msg)
        self.bot.download_file.assert_not_called()
        self.assertIn("20 MB", self.bot.reply_to.call_args.args[1])
        self.assertNotIn("reply_markup", self.bot.reply_to.call_args.kwargs)
        self.bot.get_file.return_value.file_size = 10
        with patch.object(app, "transcribe_upload", return_value=""):
            app.handle_upload(self.msg)
        self.assertIn("Não identifiquei fala", self.bot.reply_to.call_args.args[1])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg ausente")
    def test_audio_without_duplicate_mp3(self):
        for kind, ext in (("audio", "mp3"), ("document", "m4a"), ("voice", "ogg"), ("audio", "wav")):
            with self.subTest(ext=ext), tempfile.TemporaryDirectory() as work:
                path = Path(work) / ("fala." + ext)
                subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine", "-t", "1",
                                *(["-c:a", "libopus"] if ext == "ogg" else []), str(path)], check=True)
                self.bot.download_file.return_value = path.read_bytes()
                self.msg.content_type = kind
                setattr(self.msg, kind, types.SimpleNamespace(file_id="a", file_size=path.stat().st_size,
                                                            mime_type=None, file_name=path.name))
                with patch.object(app, "transcribe", return_value="Bom dia!") as speech:
                    app.handle_upload(self.msg)
                speech.assert_called_once()
                self.assertFalse(Path(speech.call_args.args[0]).exists())
                self.assertEqual(self.bot.send_message.call_args.args[1], "📝 Transcrição do áudio\nBom dia!")
                self.bot.send_audio.assert_not_called()
                self.bot.reset_mock()

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg ausente")
    def test_long_audio_preserves_last_part(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "long.ogg"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=16000:cl=mono",
                            "-t", "602", "-c:a", "libopus", str(path)], check=True)
            with patch.object(app, "transcribe", side_effect=["Início.", "Fim."]) as speech:
                self.assertEqual(app.transcribe_upload(str(path), work), "Início. Fim.")
                self.assertEqual(speech.call_count, 2)

    def test_private_uploads_only(self):
        self.assertTrue(app.private_video(self.msg))
        self.msg.content_type = "document"
        self.msg.document = types.SimpleNamespace(mime_type=None, file_name="teste.MP4")
        self.assertTrue(app.private_video(self.msg))
        self.msg.document.file_name = "teste.pdf"
        self.assertFalse(app.private_video(self.msg))
        self.msg.content_type = "video_note"
        self.assertTrue(app.private_video(self.msg))
        self.msg.chat.type = "supergroup"
        self.assertFalse(app.private_video(self.msg))

    def test_rejected_before_download(self):
        self.auth.return_value = False
        app.handle_upload(self.msg)
        self.bot.reply_to.assert_not_called()
        self.auth.return_value = True
        self.msg.video.file_size = app.UPLOAD_LIMIT + 1
        app.handle_upload(self.msg)
        self.bot.get_file.assert_not_called()
        self.assertIn("20 MB", self.bot.reply_to.call_args.args[1])

        self.assertIn("reply_markup", self.bot.reply_to.call_args.kwargs)

    def test_local_audio_only_in_authorized_private_chats(self):
        self.msg.chat.type = "group"
        app.local_audio(self.msg)
        self.msg.chat.type = "private"
        self.auth.return_value = False
        app.local_audio(self.msg)
        self.bot.reply_to.assert_not_called()
        self.auth.return_value = True
        app.local_audio(self.msg)
        self.bot.reply_to.assert_called_once()
        self.assertIn(app.AUDIO_APP_URL, self.bot.reply_to.call_args.args[1])
        self.assertIn("reply_markup", self.bot.reply_to.call_args.kwargs)
        self.bot.get_file.assert_not_called()

    def test_no_audio(self):
        with patch.object(app, "probe", return_value={"vcodec": "h264"}):
            app.handle_upload(self.msg)
        self.assertIn("não tem faixa", self.bot.reply_to.call_args.args[1])
        self.bot.send_audio.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg ausente")
    def test_mp3_before_transcript_and_cleanup(self):
        self.bot.download_file.return_value = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=64x64",
            "-f", "lavfi", "-i", "sine", "-t", "1", "-movflags", "frag_keyframe+empty_moov",
            "-f", "mp4", "pipe:1"])
        def recognize(path):
            self.bot.send_audio.assert_called_once()
            self.assertEqual(app.probe(path)["acodec"], "mp3")
            return "Olá, Brasil!"
        with patch.object(app, "transcribe", side_effect=recognize) as speech:
            app.handle_upload(self.msg)
        self.assertFalse(Path(speech.call_args.args[0]).exists())
        self.assertIn("Olá, Brasil!", self.bot.send_message.call_args.args[1])


def tearDownModule():
    DATA.cleanup()


if __name__ == "__main__":
    unittest.main()
