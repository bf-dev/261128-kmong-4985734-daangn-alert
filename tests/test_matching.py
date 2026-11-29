"""Keyword matching and cold-start coverage (2026-11-29 alert-coverage audit).

Two defects were measured on the live bot that day:

  (a) `keyword_hit` was a literal substring test, so a listing written in the other common
      Hangul spelling of a brand was thrown away: 201 of the 280 results for 몽클레르 were
      written 몽클레어 and every one was discarded. Spacing variants (스톤 아일랜드) and a
      missing latin name (BVLGARI for 불가리) were lost the same way.
  (b) a keyword that had never sent anything was also limited to listings first seen within
      10 minutes of posting, which is not most of what a quiet brand's new keyword finds
      (median first sight lag 4-10 minutes), so 몽클레어/우영미 took ~24 minutes to send.

The cases below use the real titles that were missed, and the real titles that must stay
rejected (Daangn's fuzzy search returned them for these keywords).
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TMP = tempfile.TemporaryDirectory()
os.environ.setdefault("DATA_DIR", TMP.name)


def art(title, content="", price=None):
    return {"id": "/kr/buy-sell/x/", "title": title, "content": content, "price": price}


class KeywordMatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import daangn
        cls.d = daangn

    def kinds(self, keyword, *titles):
        return [self.d.match_kind(keyword, art(t)) for t in titles]

    # --- (a) Hangul spelling variants -------------------------------------
    def test_moncler_hangul_spellings_match_each_other(self):
        self.assertEqual(self.d.match_kind("몽클레르", art("몽클레어 남성 패딩 (2사이즈)")), "alias")
        self.assertEqual(self.d.match_kind("몽클레어", art("몽클레르 마야 블랙 숏패딩 2 사이즈")), "alias")
        # A misspelling people actually use in listings.
        self.assertEqual(self.d.match_kind("몽클레어", art("몽글레어 클루니 패딩 사이즈2")), "alias")
        self.assertEqual(self.d.match_kind("몽클레르", art("25FW 몽.클.레.어 콘트린 조끼패딩")), "alias")

    def test_other_brand_spellings(self):
        self.assertEqual(self.d.match_kind("셀린느", art("셀린 트리옹프 백")), "alias")
        self.assertEqual(self.d.match_kind("셀린느", art("셀리느 트리옹프")), "alias")
        self.assertEqual(self.d.match_kind("불가리", art("BVLGARI 실크 넥타이")), "alias")
        self.assertEqual(self.d.match_kind("생로랑", art("입생노랑 남자 클러치백 팔아요.")), "alias")
        self.assertEqual(self.d.match_kind("루이비통", art("루이뷔통 스피디 25")), "alias")

    def test_spacing_variants(self):
        self.assertEqual(self.d.match_kind("스톤아일랜드", art("스톤 아일랜드 40324 후드 다운 자켓")), "exact")
        self.assertEqual(self.d.match_kind("생로랑", art("(정품) 생 로랑 체인 지갑")), "exact")
        self.assertEqual(self.d.match_kind("톰브라운", art("톰 브라운 남성 자켓")), "exact")
        self.assertEqual(self.d.match_kind("루이비통", art("Louis Vuitton 스피디")), "alias")

    def test_one_syllable_variant_rule(self):
        # 4+ syllables, same length, one syllable apart, same first two syllables.
        self.assertEqual(self.d.match_kind("스톤아일랜드", art("스톤아일랜즈 패딩")), "variant")
        self.assertEqual(self.d.match_kind("에르메스", art("에르메쓰 가방")), "variant")

    # --- the noise the filter must still keep out -------------------------
    def test_unrelated_listings_stay_rejected(self):
        cases = [
            ("몽클레어", "온러닝 파프 클라우드몬스터 W240"),
            ("몽클레르", "캐티랭 세이블 카라 캐시미어 코트"),
            ("셀린느", "캐티랭 세이블 카라 캐시미어 코트"),
            ("셀린느", "트리오페 로고 반팔 티셔츠"),
            ("톰브라운", "[백화점판/정품](2) 몽클레어 마야 패딩 블랙"),
            ("스톤아일랜드", "스톤 반집업 맨투맨"),
            ("스톤아일랜드", "스톤 울 니트"),
            ("다미아니", "14k 다이아몬드 십자가 목걸이"),
            ("다미아니", "다이아미 로즈골드 핑크/청 큐빅 귀걸이"),
            ("마르니", "마르디 메크르디 스웻셔츠"),
            ("구찌", "가구 치수 문의 주세요"),
            ("샤넬", "태그호이어 아쿠아레이서"),
        ]
        for keyword, title in cases:
            self.assertEqual(self.d.match_kind(keyword, art(title)), "",
                             f"{title!r} must not be accepted for {keyword}")

    def test_short_keywords_get_no_fuzzy_rule(self):
        # 마르니 / 마르디 differ by one syllable and both are real brands: at 3 syllables the
        # measured rule is off, only the explicit table applies.
        self.assertFalse(self.d._syllable_variant_hit(self.d.fold("마르니"), self.d.fold("마르디 메크르디")))

    def test_empty_text_is_kept(self):
        self.assertTrue(self.d.keyword_hit("샤넬", art("", "")))


class ColdStartTest(unittest.TestCase):
    """A brand-new keyword must alert within a cycle or two, and still never backfill."""

    @classmethod
    def setUpClass(cls):
        from app import config, daangn, db, state
        config.DATA_DIR = Path(TMP.name)
        config.DB_PATH = Path(TMP.name) / "alert.db"
        state.import_state({"keywords": [], "seen": [], "alerts": [], "kv": {}}, replace=True)
        db.execute("DELETE FROM keywords")
        db.execute("DELETE FROM seen")
        db.execute("DELETE FROM alerts")
        cls.config, cls.daangn, cls.db, cls.state = config, daangn, db, state
        from app import poller
        cls.poller = poller
        cls.original_fetch = daangn.fetch_articles
        cls.original_send = poller.telegram.send_alert

    @classmethod
    def tearDownClass(cls):
        cls.daangn.fetch_articles = cls.original_fetch
        cls.poller.telegram.send_alert = cls.original_send

    def setUp(self):
        self.db.execute("DELETE FROM keywords")
        self.db.execute("DELETE FROM seen")
        self.db.execute("DELETE FROM alerts")
        self.sent = []
        self.poller._attempts.clear()
        self.poller._send_fail_streak = 0
        self.poller.STATE.telegram_ok = True

        def send(a, kw, **k):
            self.sent.append(a["id"])
            return {"detected_at": datetime.now(timezone.utc), "message_id": 1}
        self.poller.telegram.send_alert = send

    def _article(self, aid, minutes_old, title="몽클레어 마야 패딩"):
        created = datetime.now(timezone.utc) - timedelta(minutes=minutes_old)
        return {"id": aid, "url": "https://www.daangn.com" + aid, "title": title,
                "content": "정품", "price": 1000000, "region": "역삼동",
                "created_at": created.isoformat(timespec="seconds"), "created_dt": created,
                "thumbnail": "", "boosted_at": created.isoformat(timespec="seconds"),
                "_created_dt_iso": created.isoformat(timespec="seconds")}

    def _cold_keyword(self, name, created_minutes_ago):
        kid = self.db.add_keyword(name)
        created = (datetime.now(timezone.utc) - timedelta(minutes=created_minutes_ago)).isoformat(timespec="seconds")
        self.db.execute("UPDATE keywords SET created_at=? WHERE id=?", (created, kid))
        return kid

    def _run(self, articles):
        def fetch(query, timeout=None):
            return [dict(a) for a in articles]
        self.daangn.fetch_articles = fetch
        return self.poller.run_cycle()

    def test_listing_found_late_still_alerts_for_a_new_keyword(self):
        """The 10-minute first-sight cap used to drop this; the 30-minute window is the bound."""
        self._cold_keyword("몽클레어", 15)
        aid = "/kr/buy-sell/moncler-cold-late/"
        # Posted 12 minutes ago, i.e. after the keyword was added, first seen now.
        summary = self._run([self._article(aid, 12)])
        self.assertIn(aid, self.sent, "a fresh listing first seen 12 min after posting was dropped")

    def test_listing_posted_before_the_keyword_never_alerts(self):
        self._cold_keyword("몽클레어", 5)
        aid = "/kr/buy-sell/moncler-cold-backlog/"
        summary = self._run([self._article(aid, 12)])
        self.assertNotIn(aid, self.sent, "a listing posted before the keyword existed must not alert")
        self.assertGreaterEqual(summary.get("cold_backlog", 0), 1)

    def test_cold_keyword_sends_a_capped_fresh_batch_then_the_rest(self):
        self._cold_keyword("몽클레어", 25)
        arts = [self._article("/kr/buy-sell/moncler-cold-%02d/" % i, i) for i in range(7)]
        s1 = self._run(arts)
        self.assertEqual(len(self.sent), self.config.COLD_START_MAX_SENDS,
                         "a cold keyword must send its newest few, not a wall of cards")
        self.assertEqual(s1.get("cold_deferred"), 7 - self.config.COLD_START_MAX_SENDS)
        s2 = self._run(arts)
        self.assertEqual(len(self.sent), 7, "the deferred listings must go on the next cycle")

    def test_variant_spelling_is_counted_and_sent(self):
        kid = self._cold_keyword("몽클레르", 15)
        self.db.execute("UPDATE keywords SET send_count=5 WHERE id=?", (kid,))
        aid = "/kr/buy-sell/moncler-variant/"
        summary = self._run([self._article(aid, 2, title="몽클레어 구스다운 블랙 패딩")])
        self.assertIn(aid, self.sent)
        self.assertGreaterEqual(summary.get("matched_variant", 0), 1)


if __name__ == "__main__":
    unittest.main()
