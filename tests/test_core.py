"""Unit tests for the pure parts: parsing, filters, freshness, caption formatting.

    .venv/bin/python -m unittest discover -s tests -v
"""
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import daangn, telegram  # noqa: E402

KST = timezone(timedelta(hours=9))


def article(**over):
    base = {
        "id": "/kr/buy-sell/goyard-bag-abc123/",
        "url": "https://www.daangn.com/kr/buy-sell/goyard-bag-abc123/",
        "title": "고야드 빅투아르 반지갑",
        "content": "풀박스, 상태 좋습니다",
        "price": 850000,
        "region": "이문동",
        "created_at": "2026-11-29T00:52:08+00:00",
        "created_dt": datetime(2026, 11, 29, 0, 52, 8, tzinfo=timezone.utc),
        "thumbnail": "",
    }
    base.update(over)
    return base


class ParseTests(unittest.TestCase):
    def test_price_with_commas_and_won(self):
        self.assertEqual(daangn.parse_price("1,600,000"), 1600000)
        self.assertEqual(daangn.parse_price("1000000"), 1000000)
        self.assertEqual(daangn.parse_price("850,000원"), 850000)
        self.assertIsNone(daangn.parse_price(""))
        self.assertIsNone(daangn.parse_price(None))

    def test_article_key_drops_query(self):
        self.assertEqual(daangn.article_key({"id": "/kr/buy-sell/x/?a=1"}), "/kr/buy-sell/x/")
        self.assertEqual(daangn.article_key({"href": "https://www.daangn.com/kr/buy-sell/y/" * 1}),
                         "https://www.daangn.com/kr/buy-sell/y/")

    def test_parse_dt_utc(self):
        dt = daangn.parse_dt("2026-11-28T14:19:38.940Z")
        self.assertEqual(dt.tzinfo, timezone.utc)
        self.assertEqual(dt.hour, 14)


class FilterTests(unittest.TestCase):
    def test_exclude_matches_title_or_content(self):
        ok, reason = daangn.matches("케이스,파우치", "", None, None, article(content="가방 케이스 포함"))
        self.assertFalse(ok)
        self.assertIn("제외어", reason)
        ok, _ = daangn.matches("케이스", "", None, None, article())
        self.assertTrue(ok)

    def test_region_substring(self):
        self.assertTrue(daangn.matches("", "이문동", None, None, article())[0])
        self.assertFalse(daangn.matches("", "강남구", None, None, article())[0])
        self.assertTrue(daangn.matches("", "", None, None, article())[0], "empty = 전국")

    def test_price_bounds(self):
        self.assertTrue(daangn.matches("", "", 500000, 1000000, article())[0])
        self.assertFalse(daangn.matches("", "", 900000, None, article())[0])
        self.assertFalse(daangn.matches("", "", None, 500000, article())[0])

    def test_price_filter_excludes_unknown_price(self):
        self.assertFalse(daangn.matches("", "", 100000, None, article(price=None))[0])


class FreshnessTests(unittest.TestCase):
    def test_fresh_window(self):
        now = datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)
        recent = article(created_dt=now - timedelta(minutes=3))
        old = article(created_dt=now - timedelta(minutes=31))
        self.assertTrue(daangn.fresh(recent, 30, now))
        self.assertFalse(daangn.fresh(old, 30, now))

    def test_missing_date_is_not_fresh(self):
        self.assertFalse(daangn.fresh(article(created_dt=None), 30))


class CaptionTests(unittest.TestCase):
    def test_caption_layout(self):
        detected = datetime(2026, 11, 29, 0, 54, 8, tzinfo=timezone.utc)
        cap = telegram.build_caption(article(), "고야드", detected)
        self.assertIn("새 상품 알림", cap)
        self.assertIn("키워드: 고야드", cap)
        self.assertIn("[당근마켓]", cap)
        self.assertIn("850,000원", cap)
        self.assertIn("이문동", cap)
        self.assertIn("게시 2026. 11. 29. 09:52:08", cap)      # KST
        self.assertIn("(2분 전)", cap)
        self.assertIn("https://www.daangn.com/kr/buy-sell/goyard-bag-abc123/", cap)

    def test_caption_is_escaped_and_bounded(self):
        cap = telegram.build_caption(article(title="<b>x</b> & " + "가" * 300), "고야드",
                                     datetime.now(timezone.utc))
        self.assertNotIn("<b>x</b>", cap)
        self.assertLessEqual(len(cap), 1024)

    def test_keyboard_has_link_and_copy(self):
        kb = telegram.build_keyboard("https://example.test/x")
        flat = [b for row in kb for b in row]
        self.assertTrue(any(b.get("url") == "https://example.test/x" for b in flat))
        self.assertTrue(any(b.get("copy_text", {}).get("text") == "https://example.test/x" for b in flat))


if __name__ == "__main__":
    unittest.main()


class KeywordHitTests(unittest.TestCase):
    def test_title_and_content(self):
        self.assertTrue(daangn.keyword_hit("샤넬", article(title="샤넬 클래식")))
        self.assertTrue(daangn.keyword_hit("샤넬", article(title="명품 가방", content="샤넬 정품")))
        self.assertFalse(daangn.keyword_hit("샤넬", article(title="태그호이어 아쿠아레이서",
                                                            content="실버 스틸 시계")))

    def test_latin_alias(self):
        self.assertTrue(daangn.keyword_hit("디올", article(title="DIOR 카펜터 진")))
        self.assertTrue(daangn.keyword_hit("루이비통", article(title="Louis Vuitton 스피디")))
        self.assertFalse(daangn.keyword_hit("로에베", article(title="로우로우 타임리스 월렛")))
