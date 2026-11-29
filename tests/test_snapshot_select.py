"""Snapshot-selection regressions for the 2026-11-29 empty-state incident.

`scripts/safe-deploy.sh` falls back to an uploaded `daangn-alert-state` artifact when the live
export fails. The app uploads a snapshot 1-2 s BEFORE the boot import, so the newest artifact
after a restart is an EMPTY 248-byte snapshot (`keywords: []`, observed 2026-11-29T14:59:13Z).
A redeploy in that window used to boot with 0 keywords and send nothing. `scripts/select_snapshot.py`
picks the newest USABLE snapshot and makes the deploy fail when none exists.

    .venv/bin/python -m unittest discover -s tests -v
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import select_snapshot  # noqa: E402

EMPTY_SNAPSHOT = {
    "version": 3, "exported_at": "2026-11-29T14:59:12+00:00", "app": "daangn-keyword-alert",
    "customer_id": "4985734", "app_version": "1.9.1", "keywords": [], "seen": [],
    "sightings": [], "alerts": [], "kv": {"booted_at": "2026-11-29T14:59:11+00:00"},
}


def snapshot(keywords):
    snap = dict(EMPTY_SNAPSHOT)
    snap["keywords"] = [{"id": i + 1, "keyword": kw, "active": 1, "created_at": "2026-11-28T12:00:00+00:00"}
                        for i, kw in enumerate(keywords)]
    return snap


class SnapshotSelectTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, payload):
        path = self.dir / name
        if isinstance(payload, (dict, list)):
            payload = json.dumps(payload, ensure_ascii=False)
        path.write_text(payload, encoding="utf-8")
        return path

    def artifact(self, ms, stamp, payload):
        return self.write("%d-daangn-alert-state-%s.json" % (ms, stamp), payload)

    # --- the three acceptance cases -------------------------------------------------------

    def test_newest_empty_falls_back_to_older_valid(self):
        older = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬", "롤렉스"]))
        newest = self.artifact(1795964353037, "20261129T145912Z", EMPTY_SNAPSHOT)
        chosen, skipped = select_snapshot.select_snapshot([newest, older])
        self.assertEqual(chosen, older)
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][0], newest)
        # The observed 248-byte empty snapshot is caught by the byte floor; an empty keywords
        # list that grew past the floor is caught by the keywords check (case below).
        self.assertIn("floor", skipped[0][1])

    def test_only_empty_snapshots_is_an_error(self):
        self.artifact(1795963726946, "20261129T144846Z", EMPTY_SNAPSHOT)
        self.artifact(1795964353037, "20261129T145912Z", EMPTY_SNAPSHOT)
        with self.assertRaises(select_snapshot.NoUsableSnapshot) as ctx:
            select_snapshot.select_snapshot(list(self.dir.iterdir()))
        self.assertIn("refusing to boot with 0 keywords", str(ctx.exception))
        self.assertEqual(len(ctx.exception.skipped), 2)

    def test_newest_valid_is_chosen(self):
        older = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        newest = self.artifact(1795964353037, "20261129T145912Z", snapshot(["샤넬", "롤렉스"]))
        chosen, skipped = select_snapshot.select_snapshot([older, newest])
        self.assertEqual(chosen, newest)
        self.assertEqual(skipped, [])

    # --- the other unusable shapes -------------------------------------------------------

    def test_truncated_file_below_byte_floor_is_skipped(self):
        valid = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        truncated = self.artifact(1795964353037, "20261129T145912Z", '{"keywords": ["샤넬"]}')
        self.assertLess(truncated.stat().st_size, select_snapshot.MIN_BYTES)
        chosen, skipped = select_snapshot.select_snapshot([valid, truncated])
        self.assertEqual(chosen, valid)
        self.assertIn("byte floor", skipped[0][1])

    def test_empty_keywords_past_the_floor_is_rejected_by_keywords(self):
        # After a failed boot import the poller starts filling `seen` within seconds, so the
        # 1-2 s-later upload can be well above the floor and still hold `keywords: []`.
        empty = dict(EMPTY_SNAPSHOT)
        empty["seen"] = ["/kr/buy-sell/seen-%03d/" % i for i in range(20)]
        path = self.artifact(1795964353037, "20261129T145912Z", empty)
        self.assertGreater(path.stat().st_size, select_snapshot.MIN_BYTES)
        self.assertEqual(select_snapshot.reject_reason(path), "empty keywords list")

    def test_invalid_json_is_skipped(self):
        valid = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        broken = self.artifact(1795964353037, "20261129T145912Z",
                               '{"keywords": ["샤넬"], "seen": [' + "x" * 400)
        chosen, skipped = select_snapshot.select_snapshot([valid, broken])
        self.assertEqual(chosen, valid)
        self.assertIn("not valid UTF-8 JSON", skipped[0][1])

    def test_keywords_not_a_list_is_skipped(self):
        valid = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        weird = self.artifact(1795964353037, "20261129T145912Z",
                              {"keywords": [], "seen": ["x" * 600]})
        weird.write_text(json.dumps({"keywords": "샤넬", "seen": ["x" * 600]}), encoding="utf-8")
        chosen, _ = select_snapshot.select_snapshot([valid, weird])
        self.assertEqual(chosen, valid)

    def test_other_customers_snapshot_is_skipped(self):
        valid = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        other = dict(snapshot(["다른고객"]))
        other["customer_id"] = "1111111"
        foreign = self.artifact(1795964353037, "20261129T145912Z", other)
        chosen, skipped = select_snapshot.select_snapshot([valid, foreign], customer_id="4985734")
        self.assertEqual(chosen, valid)
        self.assertIn("belongs to customer 1111111", skipped[0][1])

    def test_no_candidates_is_an_error(self):
        with self.assertRaises(select_snapshot.NoUsableSnapshot):
            select_snapshot.select_snapshot([])

    def test_order_uses_artifact_id_prefix_not_mtime(self):
        # The live tree is globbed by a shell; mtimes can all be equal after a copy, so the
        # artifact row id in the filename is the real order.
        older = self.artifact(1795963478000, "20261129T144435Z", snapshot(["오래된", "키워드"]))
        newer = self.artifact(1795964353037, "20261129T145912Z", snapshot(["새키워드"]))
        same = 1795960000
        os.utime(older, (same, same))
        os.utime(newer, (same, same))
        chosen, _ = select_snapshot.select_snapshot([older, newer])
        self.assertEqual(chosen, newer)

    # --- CLI contract used by safe-deploy.sh ---------------------------------------------

    def test_main_prints_path_and_exits_0(self):
        valid = self.artifact(1795963478000, "20261129T144435Z", snapshot(["샤넬"]))
        self.artifact(1795964353037, "20261129T145912Z", EMPTY_SNAPSHOT)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = select_snapshot.main(["--customer-id", "4985734", str(self.dir)])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), str(valid))
        self.assertIn("skip", err.getvalue())
        self.assertIn("daangn-alert-state-20261129T145912Z.json", err.getvalue())

    def test_main_fails_loudly_when_nothing_is_usable(self):
        self.artifact(1795964353037, "20261129T145912Z", EMPTY_SNAPSHOT)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = select_snapshot.main([str(self.dir)])
        self.assertEqual(code, 2)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("ERROR: no usable state snapshot", err.getvalue())

    def test_main_with_unmatched_glob_fails_loudly(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = select_snapshot.main([str(self.dir / "nothing-here")])
        self.assertEqual(code, 2)
        self.assertIn("0 candidate(s)", err.getvalue())


if __name__ == "__main__":
    unittest.main()
