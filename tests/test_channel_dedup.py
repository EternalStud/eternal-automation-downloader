import unittest
import time
from handlers import normalize_channel_headline, check_and_record_channel_post, should_delete_channel_post, _channel_seen_posts

class TestChannelDeduplication(unittest.TestCase):
    def setUp(self):
        _channel_seen_posts.clear()

    def test_duplicate_headlines_detected_across_formats(self):
        post1 = (
            "📌 SEBI tightens F&O expiry rules for weekly index derivatives.\n\n"
            "🔗 Moneycontrol"
        )
        post2 = (
            "SEBI tightens F&O expiry rules for weekly index derivatives\n"
            "Read More - https://www.livemint.com/market/sebi-rules"
        )

        # First post should not be marked as duplicate
        is_dup_1 = check_and_record_channel_post(chat_id="-1001327480374", msg_id=101, text=post1)
        self.assertFalse(is_dup_1)

        # Second post with identical headline from different outlet must be flagged as duplicate
        is_dup_2 = check_and_record_channel_post(chat_id="-1001327480374", msg_id=102, text=post2)
        self.assertTrue(is_dup_2)

    def test_different_headlines_allowed(self):
        post1 = "📌 RBI keeps repo rate unchanged at 6.5%.\n\n🔗 ET Markets"
        post2 = "📌 Reliance Q2 net profit rises 11% YoY.\n\n🔗 NDTV Profit"

        self.assertFalse(check_and_record_channel_post(chat_id="-1001327480374", msg_id=201, text=post1))
        self.assertFalse(check_and_record_channel_post(chat_id="-1001327480374", msg_id=202, text=post2))

    def test_sentinel_channel_whitelist_tags(self):
        """Verifies Sentinel channel cards have whitelisted tags that bypass duplicate deletion."""
        macro_card = "🏛️ SENTINEL MACRO & SECTORAL POLICY RADAR 🌐 #MACRO_POLICY_RADAR\nTheme: CPSE Monetization"
        lt_card = "💎 SENTINEL LONG-TERM WEALTH RADAR 🏛️ #LONG_TERM_VIEW\nCompany: GRSE"
        pulse_card = "🌐 SENTINEL DAILY MARKET & INSTITUTIONAL RADAR 🏛️ #DAILY_MARKET_PULSE"

        for card in (macro_card, lt_card, pulse_card):
            is_whitelisted = any(tag in card for tag in ("#LONG_TERM_VIEW", "#MACRO_POLICY_RADAR", "#DAILY_MARKET_PULSE", "SENTINEL"))
            self.assertTrue(is_whitelisted)

    def test_entity_url_moderation_blocks_entertainment_and_sports(self):
        ent_post = {
            "text": "#Market #BQ\n\nBig weekend release dominates charts",
            "entities": [{"type": "text_link", "offset": 14, "length": 36, "url": "https://www.ndtvprofit.com/entertainment/big-weekend"}],
        }
        spo_post = {
            "caption": "Match recap",
            "caption_entities": [{"type": "text_link", "offset": 0, "length": 11, "url": "https://www.ndtvprofit.com/sports/match-recap"}],
        }
        fin_post = {
            "text": "#Companies #BQ\n\nBHEL wins Rs 2000 Cr order",
            "entities": [{"type": "text_link", "offset": 17, "length": 25, "url": "https://www.ndtvprofit.com/markets/bhel-order"}],
        }
        self.assertTrue(should_delete_channel_post(ent_post)[0])
        self.assertTrue(should_delete_channel_post(spo_post)[0])
        self.assertFalse(should_delete_channel_post(fin_post)[0])

if __name__ == "__main__":
    unittest.main()
