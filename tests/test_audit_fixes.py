import os
import json
import tempfile
import threading
import unittest
from unittest.mock import patch, MagicMock

import config
import downloader
import handlers
import users as users_mod
import mtproto_uploader
import cookie_refresher
import delivery
from telegram_api import sanitize_error


class TestAuditFixes(unittest.TestCase):
    def test_youtube_cookieless_first_cascade(self):
        cascade = downloader._youtube_cookie_mode_cascade("https://youtube.com/shorts/Wxh-d9jI_aI?si=123")
        self.assertGreaterEqual(len(cascade), 2)
        # Tier 1 must be cookie-less default
        self.assertEqual(cascade[0], (False, None))
        # Tier 2 must be cookie-less android_vr/ios/web client fallback
        self.assertFalse(cascade[1][0])
        self.assertIn("android_vr", cascade[1][1]["youtube"]["player_client"])

        # Facebook starts cookie-less first to avoid logged-in Comet format breakage
        with patch.object(downloader, "COOKIES_FILE", "/nonexistent/cookies.txt"):
            fb_cascade = downloader._cookie_mode_cascade("https://www.facebook.com/reel/123")
            self.assertEqual(fb_cascade, [(False, None)])

        fd, cpath = tempfile.mkstemp(suffix=".txt")
        os.write(fd, b"# Netscape HTTP Cookie File\n")
        os.close(fd)
        try:
            with patch.object(downloader, "COOKIES_FILE", cpath):
                fb_with_c = downloader._cookie_mode_cascade("https://www.facebook.com/reel/123")
                self.assertEqual(fb_with_c, [(False, None), (True, None)])
                ig_with_c = downloader._cookie_mode_cascade("https://www.instagram.com/reel/abc/")
                self.assertEqual(ig_with_c, [(True, None), (False, None)])
        finally:
            if os.path.exists(cpath):
                os.remove(cpath)

    def test_youtube_portrait_shorts_1080p_selector(self):
        opts = downloader.build_ydl_opts("bv*[vcodec^=avc1][height<=1920][width<=1920]+ba", use_cookies=False)
        self.assertNotIn("cookiefile", opts)
        self.assertNotIn("nocheckcertificate", opts)
        self.assertIn("height<=1920", opts["format"])
        self.assertIn("width<=1920", opts["format"])

    def test_probe_media_info_skips_short_and_custom_platforms(self):
        with patch("downloader.yt_dlp.YoutubeDL") as mock_ydl:
            for url in (
                "https://pin.it/abc123",
                "https://www.threads.com/@user/post/123",
                "https://x.com/user/status/123",
                "https://youtube.com/shorts/Wxh-d9jI_aI",
                "https://www.facebook.com/share/p/123/",
                "https://www.instagram.com/p/CefhFsOIoFz/",
            ):
                self.assertIsNone(downloader.probe_media_info(url))
            mock_ydl.assert_not_called()

    def test_facebook_balanced_bracket_carousel_extraction(self):
        # Nested '[]' inside nodes previously caused search_scope.find("]") to truncate after 1st item!
        html_blob = r'''
        "mediaset_token":"pcb.555555555555555",
        "all_subattachments":{"count":2,"nodes":[
          {"deduplication_key":"k1","ranges":[],"media":{"__typename":"Photo","viewer_image":{"uri":"https:\/\/scontent.xx.fbcdn.net\/v\/t39.99422-6\/100_1_1_n.jpg?ctp=s1080x1080"},"id":"1001"}},
          {"deduplication_key":"k2","ranges":[],"media":{"__typename":"Photo","viewer_image":{"uri":"https:\/\/scontent.xx.fbcdn.net\/v\/t39.99422-6\/200_2_2_n.jpg?ctp=s1080x1080"},"id":"1002"}}
        ]}
        '''
        data = downloader.extract_facebook_attachment_media(html_blob)
        self.assertEqual(len(data["items"]), 2)
        self.assertEqual(data["items"][0]["id"], "1001")
        self.assertEqual(data["items"][1]["id"], "1002")

    def test_twitter_status_id_variants_and_media_only_tweet(self):
        self.assertEqual(
            downloader.parse_twitter_status_id("https://x.com/i/web/status/2092237722656407796"),
            "2092237722656407796",
        )
        self.assertEqual(
            downloader.parse_twitter_status_id("https://fxtwitter.com/user/status/987654321"),
            "987654321",
        )

    def test_trusted_domains_and_url_regex_include_threads_com(self):
        self.assertTrue(downloader.is_safe_url("https://www.threads.com/@zuck/post/123"))
        urls = downloader.extract_urls("See threads.com/@user/post/abc and reddit.com/r/python/comments/1")
        self.assertEqual(len(urls), 2)
        self.assertTrue(urls[0].startswith("https://threads.com/"))
        self.assertTrue(urls[1].startswith("https://reddit.com/"))

    def test_ssrf_safe_session_blocks_private_redirects(self):
        sess = downloader.SafeSession()
        mock_resp = MagicMock()
        mock_resp.url = "https://example.com/start"
        mock_resp.is_redirect = True
        mock_resp.headers = {"location": "http://127.0.0.1:8000/admin"}
        mock_req = MagicMock()
        with patch("requests.Session.resolve_redirects", return_value=iter([MagicMock(url="http://127.0.0.1:8000/admin", headers={})])):
            with self.assertRaises(ValueError):
                list(sess.resolve_redirects(mock_resp, mock_req, yield_requests=True))

    def test_token_sanitization(self):
        with patch.object(config, "BOT_TOKEN", "999999:SECRET_TEST_TOKEN_VALUE"):
            err = "HTTPSConnectionPool: Max retries exceeded with url: /bot999999:SECRET_TEST_TOKEN_VALUE/getUpdates"
            cleaned = sanitize_error(err)
            self.assertNotIn("SECRET_TEST_TOKEN_VALUE", cleaned)
            self.assertIn("[REDACTED_TOKEN]", cleaned)

    def test_mtproto_uploader_has_admin_handle(self):
        self.assertTrue(hasattr(mtproto_uploader, "ADMIN_HANDLE"))

    def test_channel_post_unwanted_url_moderation(self):
        post_ent = {
            "text": "Breaking celebrity news",
            "entities": [{"type": "text_link", "offset": 0, "length": 8, "url": "https://example.com/entertainment/gossip"}],
        }
        flag, reason = handlers.should_delete_channel_post(post_ent)
        self.assertTrue(flag)
        self.assertIn("unwanted_url", reason)

        fin_post = {
            "text": "NSE Nifty hits new high",
            "entities": [{"type": "text_link", "offset": 0, "length": 9, "url": "https://example.com/markets/nifty"}],
        }
        flag2, _ = handlers.should_delete_channel_post(fin_post)
        self.assertFalse(flag2)

    def test_no_markdown_inside_html_in_handlers_and_users(self):
        for fname in ("handlers.py", "users.py", "health.py", "delivery.py"):
            path = os.path.join(os.path.dirname(os.path.dirname(__file__)), fname)
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            self.assertNotIn("<b>*", content, f"Markdown asterisk found inside <b> in {fname}")
            self.assertNotIn("*</b>", content, f"Markdown asterisk found inside </b> in {fname}")

    def test_users_trial_slot_reservation_prevents_race(self):
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            with patch("users.USERS_FILE", path):
                users_mod.invalidate_users_cache()
                users_mod._IN_FLIGHT_TRIAL_SLOTS.clear()
                users_mod.save_users({
                    "55555": {
                        "name": "Tester",
                        "role": "trial",
                        "trial_used": 9,
                        "free_bytes_used": 0,
                        "free_month": users_mod.datetime.now().strftime("%Y-%m"),
                    }
                })
                # Only 1 trial left -> first reservation succeeds, second fails
                self.assertTrue(users_mod.reserve_trial_slot("55555"))
                self.assertFalse(users_mod.reserve_trial_slot("55555"))
                users_mod.release_trial_slot("55555")
                self.assertTrue(users_mod.reserve_trial_slot("55555"))
                users_mod.release_trial_slot("55555")
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_cookie_refresher_preserves_yt_auth_session(self):
        fd, path = tempfile.mkstemp(suffix=".txt")
        os.close(fd)
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write("# Netscape HTTP Cookie File\n")
                f.write(".youtube.com\tTRUE\t/\tTRUE\t1900000000\tSID\tauth_sid_val\n")
                f.write(".youtube.com\tTRUE\t/\tTRUE\t1900000000\tVISITOR_INFO1_LIVE\tkeep_me\n")
            with patch("cookie_refresher.requests.Session") as mock_sess:
                mock_sess.return_value.cookies = []
                cookie_refresher.refresh_visitor_tokens(path)
            with open(path, "r", encoding="utf-8") as f:
                txt = f.read()
            self.assertIn("VISITOR_INFO1_LIVE\tkeep_me", txt)
            self.assertIn("SID\tauth_sid_val", txt)
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_delivery_audio_mime_matching(self):
        self.assertEqual(delivery._audio_mime_for_ext(".mp3"), "audio/mpeg")
        self.assertEqual(delivery._audio_mime_for_ext(".m4a"), "audio/mp4")
        self.assertEqual(delivery._audio_mime_for_ext(".ogg"), "audio/ogg")

    def test_facebook_numeric_cluster_handles_decimal_rollover(self):
        known = ["1000904919739346", "1000904939739344", "1000905009739337"]
        # Photo 18 rolled over from 10009049... to 10009055... (previously dropped by [:7]/[:8] prefix!)
        self.assertTrue(downloader._is_in_fb_id_cluster("1000905569739281", known, token_num="1000907203072451"))
        # Reject owner ID (15 digits, different range) and unrelated post/epoch ID
        self.assertFalse(downloader._is_in_fb_id_cluster("100094595401178", known, token_num="1000907203072451"))
        self.assertFalse(downloader._is_in_fb_id_cluster("122142312915465969", known, token_num="1000907203072451"))
        self.assertFalse(downloader._is_in_fb_id_cluster("1000907203072451", known, token_num="1000907203072451"))

        fake_mediaset_html = (
            '"1000904919739346","1000905033072668","1000905569739281",'
            '"100094595401178","122142312915465969"'
        )
        extracted = downloader.extract_facebook_mediaset_photo_ids(
            fake_mediaset_html, mediaset_token="pcb.1000907203072451", known_ids=known, expected=18
        )
        self.assertIn("1000905033072668", extracted)
        self.assertIn("1000905569739281", extracted)
        self.assertNotIn("100094595401178", extracted)
        self.assertNotIn("122142312915465969", extracted)

    def test_facebook_bidirectional_carousel_expansion(self):
        att = {
            "items": [
                {"kind": "photo", "url": "https://scontent.xx.fbcdn.net/v/t39.30808-6/11_1_1_n.jpg", "id": "1000904900000001"},
                {"kind": "photo", "url": "https://scontent.xx.fbcdn.net/v/t39.30808-6/12_2_2_n.jpg", "id": "1000905000000002"},
            ],
            "mediaset_token": "pcb.1000907203072451",
            "expected_count": 3,
            "_raw_html": "",
        }
        # First photo page has prevMedia already seen (1000904900000001) and nextMedia holding photo #3 (1000905500000003)
        mock_pages = {
            "set=pcb.1000907203072451&type=3": MagicMock(status_code=200, text="empty"),
            "fbid=1000905000000002": MagicMock(
                status_code=200,
                text=(
                    '1000907203072451 '
                    '"prevMedia":{"edges":[{"node":{"__typename":"Photo","id":"1000904900000001"}}]},'
                    '"nextMedia":{"edges":[{"node":{"__typename":"Photo","id":"1000905500000003"}}]}'
                ),
            ),
            "fbid=1000905500000003": MagicMock(
                status_code=200,
                text='"1000905500000003" "viewer_image":{"uri":"https://scontent.xx.fbcdn.net/v/t39.30808-6/13_3_3_n.jpg?ctp=s1080x1080"}',
            ),
        }

        def fake_fetch(u):
            for k, v in mock_pages.items():
                if k in u:
                    return v
            return None

        with patch("downloader.fetch_facebook_post_html", side_effect=fake_fetch):
            out = downloader.expand_facebook_album_attachments(att, target_post_id="1000907203072451")
        self.assertEqual(len(out), 3)
        self.assertEqual([x["id"] for x in out], ["1000904900000001", "1000905000000002", "1000905500000003"])

    def test_probe_skips_all_fb_share_links_and_ydl_opts_optimized(self):
        with patch("downloader.yt_dlp.YoutubeDL") as mock_ydl:
            self.assertIsNone(downloader.probe_media_info("https://www.facebook.com/share/1JRCjpeTEk/"))
            self.assertIsNone(downloader.probe_media_info("https://fb.watch/abc123/"))
            mock_ydl.assert_not_called()

        opts = downloader.build_ydl_opts("best", use_cookies=False)
        self.assertTrue(opts.get("noprogress"))
        self.assertGreaterEqual(opts.get("socket_timeout", 0), 20)

    def test_facebook_permalink_video_extracts_progressive_urls_and_sets_signal(self):
        fake_html = r'''
        <script>
        {"post_id":"4088651781270123","attachments":[{"media":{"__typename":"Video","id":"4088651781270123"}}],
        "videoDeliveryResponseFragment":{"progressive_urls":[
          {"metadata":{"quality":"SD"},"progressive_url":"https:\/\/video.xx.fbcdn.net\/sd.mp4?a=1"},
          {"metadata":{"quality":"HD"},"progressive_url":"https:\/\/video.xx.fbcdn.net\/hd.mp4?b=2"}
        ]}}
        </script>
        '''
        data = downloader.extract_facebook_attachment_media(fake_html, is_reel=False, target_post_id="4088651781270123")
        self.assertTrue(data.get("has_video_signal"))
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["kind"], "video")
        self.assertEqual(data["items"][0]["url"], "https://video.xx.fbcdn.net/hd.mp4?b=2")

    def test_extract_facebook_media_never_degrades_video_to_text_only(self):
        fake_resp = MagicMock(
            status_code=200,
            text='<meta property="og:description" content="A long enough caption for testing text fallback guard."><script>"videoDeliveryResponseFragment":{"dash_manifest":"<MPD/>"}</script>',
        )
        with patch("downloader._resolve_share_redirect", return_value="https://www.facebook.com/groups/1/permalink/4088651781270123/"), \
             patch("downloader.fetch_facebook_ssr_metadata", return_value=fake_resp.text), \
             patch("downloader.fetch_facebook_post_html", return_value=fake_resp), \
             patch("downloader._fetch_facebook_html_nocookie", return_value=None):
            res = downloader.extract_facebook_media("https://www.facebook.com/share/v/195Ctef4cM/")
            self.assertIsNone(res)

            # Explicit non-video text-only post still works when no video signal is present
            text_only_resp = MagicMock(
                status_code=200,
                text='<meta property="og:description" content="Pure text announcement with zero attached media for subscribers.">',
            )
        with patch("downloader.fetch_facebook_ssr_metadata", return_value=text_only_resp.text), \
             patch("downloader.fetch_facebook_post_html", return_value=text_only_resp):
            ok_text = downloader.extract_facebook_media("https://www.facebook.com/page/posts/123456789012345/")
            self.assertTrue(ok_text and ok_text[0][0] == "text_only")

    def test_twitter_and_threads_never_degrade_video_to_text_only(self):
        with tempfile.TemporaryDirectory() as td:
            with patch("downloader._twitter_from_fxtwitter", return_value={
                "text": "Watch this clip",
                "photos": [],
                "videos": ["https://video.twimg.com/clip.mp4"],
                "author_name": "Test",
                "author_handle": "test",
            }), patch("downloader._twitter_from_graphql", return_value=None), \
                 patch("downloader._twitter_from_syndication", return_value=None), \
                 patch("downloader._twitter_fetch_thread", return_value=[]), \
                 patch("downloader._download_binary", return_value=False):
                self.assertIsNone(downloader.extract_twitter_media("https://x.com/test/status/123456", td))

            threads_html = (
                '<meta property="og:description" content="Threads video post">'
                '<script type="application/json">{"video_versions":[{"url":"https://scontent.cdninstagram.com/v.mp4","width":720,"height":1280}]}</script>'
            )
            fake_th_sess = MagicMock()
            fake_th_sess.get.return_value = MagicMock(status_code=200, text=threads_html)
            with patch("downloader.get_auth_session", return_value=fake_th_sess), \
                 patch("downloader._download_binary", return_value=False):
                self.assertIsNone(downloader.extract_threads_media("https://www.threads.net/@u/post/ABC", td))

    def test_download_media_fb_cookie_cascade_and_pinterest_canonicalization(self):
        # 1. Verify pin.it -> /pin/<id>/feedback/... is resolved & canonicalized before yt-dlp
        seen_urls = []

        class FakePinYDL:
            def __init__(self, opts):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def extract_info(self, url, download=False):
                seen_urls.append(url)
                raise Exception("stop")

        with tempfile.TemporaryDirectory() as td, \
             patch("downloader._resolve_share_redirect", return_value="https://in.pinterest.com/pin/821766263306962047/feedback/?invite_code=xyz"), \
             patch("downloader.extract_pinterest_media", return_value=None), \
             patch("downloader.yt_dlp.YoutubeDL", FakePinYDL):
            try:
                downloader.download_media("https://pin.it/4Y2Fj9IfZ", lambda *a: None, job_dir=td)
            except Exception:
                pass
        self.assertEqual(seen_urls[0], "https://in.pinterest.com/pin/821766263306962047/")

        # 2. Verify Facebook cascades from cookie-less to cookies on error (or cookies -> cookie-less)
        fd, cpath = tempfile.mkstemp(suffix=".txt")
        os.write(fd, b"# Netscape HTTP Cookie File\n")
        os.close(fd)
        cookie_attempts = []
        try:
            class FakeFbYDL:
                def __init__(self, opts):
                    self.has_cookie = "cookiefile" in opts
                    cookie_attempts.append(self.has_cookie)
                def __enter__(self):
                    return self
                def __exit__(self, *a):
                    return False
                def extract_info(self, url, download=False):
                    raise Exception("ERROR: [facebook] 4088651781270123: No video formats found!")

            with tempfile.TemporaryDirectory() as td, \
                 patch.object(downloader, "COOKIES_FILE", cpath), \
                 patch("downloader._resolve_share_redirect", return_value="https://www.facebook.com/groups/1/permalink/4088651781270123/"), \
                 patch("downloader.extract_facebook_media", return_value=None), \
                 patch("downloader.extract_direct_media", return_value=None), \
                 patch("downloader.yt_dlp.YoutubeDL", FakeFbYDL):
                try:
                    downloader.download_media("https://www.facebook.com/share/v/195Ctef4cM/", lambda *a: None, job_dir=td)
                except Exception:
                    pass
            # Attempt 1: False (cookie-less), Attempt 2: True (cookies.txt)
            self.assertEqual(cookie_attempts, [False, True])
        finally:
            if os.path.exists(cpath):
                os.remove(cpath)

    def test_gt_2gb_mtproto_client_restricted_to_owner_only(self):
        uploader = mtproto_uploader.MTProtoUploader()
        uploader._bot_client = MagicMock(is_connected=True)
        uploader._user_client = MagicMock(is_connected=True)
        uploader._is_premium = True

        with patch.object(mtproto_uploader, "OWNER_ID", "999999999"), \
             patch("os.path.exists", return_value=True), \
             patch("os.path.getsize", return_value=2665 * 1024 * 1024):
            # Non-owner blocked from >2GB even when Premium user client is active
            c_other, over_other = uploader._select_client("big.mp4", chat_id=999999)
            self.assertIsNone(c_other)
            self.assertTrue(over_other)

            # Owner allowed via Premium user client
            c_owner, over_owner = uploader._select_client("big.mp4", chat_id=999999999)
            self.assertIs(c_owner, uploader._user_client)
            self.assertFalse(over_owner)

        # For <=2GB when bot client is down, non-owner must NEVER fall back to owner's user_client
        uploader._bot_client = None
        with patch.object(mtproto_uploader, "OWNER_ID", "999999999"), \
             patch("os.path.exists", return_value=True), \
             patch("os.path.getsize", return_value=100 * 1024 * 1024):
            c_other_small, _ = uploader._select_client("med.mp4", chat_id=999999)
            self.assertIsNone(c_other_small)
            c_owner_small, _ = uploader._select_client("med.mp4", chat_id=999999999)
            self.assertIs(c_owner_small, uploader._user_client)

        # User client sends to bot username (delivers inside bot chat, not Saved Messages)
        uploader._bot_username = "EternalAutomationBot"
        with patch.object(mtproto_uploader, "OWNER_ID", "999999999"):
            self.assertEqual(uploader._resolve_target_peer(uploader._user_client, 999999999), "EternalAutomationBot")
            self.assertEqual(uploader._resolve_target_peer(uploader._bot_client, 999999999), 999999999)

    def test_oversized_file_aborts_before_download_starts(self):
        process_called = []

        class FakeOversizedYDL:
            def __init__(self, opts):
                self.opts = opts
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def extract_info(self, url, download=False):
                return {"id": "big", "title": "Huge Movie", "filesize": 2665 * 1024 * 1024}
            def process_ie_result(self, info, download=True):
                process_called.append(True)
                return info

        with tempfile.TemporaryDirectory() as td, \
             patch("downloader.yt_dlp.YoutubeDL", FakeOversizedYDL):
            with self.assertRaises(downloader.FileSizeLimitExceeded):
                downloader.download_media(
                    "https://example.com/big_movie.mkv",
                    lambda *a: None,
                    job_dir=td,
                    max_bytes=2000 * 1024 * 1024,
                )
        self.assertEqual(process_called, [])


if __name__ == "__main__":
    unittest.main()
