"""The dropped-jobs record: one entry per job, re-checked once per settings change."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import dropped_jobs  # noqa: E402
from job_key import make_key  # noqa: E402


def drop(reason="skills", company="Acme", title="Platform Engineer", url="https://jobs.test/1"):
    return {"url": url, "title": title, "company": company, "location": "Berlin, DE", "reason": reason}


class DroppedJobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "job_scraper" / "dropped_jobs.json"

    def load(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def test_missing_or_empty_file_reads_as_empty(self):
        self.assertEqual(dropped_jobs.due_for_recheck(self.path, "v1"), [])
        self.path.parent.mkdir()
        self.path.write_text("", encoding="utf-8")
        self.assertEqual(dropped_jobs.due_for_recheck(self.path, "v1"), [])
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop()], "v1"), 1)

    def test_extra_matched_core_is_kept_and_follows_a_new_version(self):
        item = {**drop(), "matched_core": ["SQL"]}
        dropped_jobs.record_drops(self.path, [item], "v1")
        key = make_key("Acme", "Platform Engineer")
        self.assertEqual(self.load()[key]["matched_core"], ["SQL"])
        dropped_jobs.record_drops(self.path, [{**item, "matched_core": ["SQL", "DAX"]}], "v2")
        self.assertEqual(self.load()[key]["matched_core"], ["SQL", "DAX"])
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop()], "v3"), 0)
        self.assertNotIn("matched_core", self.load()[key])

    def test_corrupt_file_raises_and_is_not_replaced(self):
        self.path.parent.mkdir()
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError) as ctx:
            dropped_jobs.record_drops(self.path, [drop()], "v1")
        self.assertIn(str(self.path), str(ctx.exception))
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{not json")

    def test_record_drops_stores_fields_and_key(self):
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop()], "v1"), 1)
        entry = self.load()[make_key("Acme", "Platform Engineer")]
        self.assertEqual(entry["key"], make_key("Acme", "Platform Engineer"))
        self.assertEqual((entry["url"], entry["title"], entry["company"], entry["location"]),
                         ("https://jobs.test/1", "Platform Engineer", "Acme", "Berlin, DE"))
        self.assertEqual((entry["reason"], entry["version"]), ("skills", "v1"))
        self.assertRegex(entry["first_seen"], r"^\d{4}-\d{2}-\d{2}$")

    def test_record_drops_is_idempotent(self):
        # Review Focus 5: a second /scan with the same settings adds nothing.
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop()], "v1"), 1)
        before = self.path.read_text(encoding="utf-8")
        again = drop(url="https://other.test/copy")  # same role, different link
        self.assertEqual(dropped_jobs.record_drops(self.path, [again, drop()], "v1"), 0)
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)
        self.assertEqual(len(self.load()), 1)

    def test_repeat_inside_one_call_counts_once(self):
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop(), drop(url="https://x.test/2")], "v1"), 1)

    def test_new_version_updates_version_and_reason_but_keeps_first_seen(self):
        dropped_jobs.record_drops(self.path, [drop("skills")], "v1")
        key = make_key("Acme", "Platform Engineer")
        data = self.load()
        data[key]["first_seen"] = "2026-01-02"
        self.path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(dropped_jobs.record_drops(self.path, [drop("title")], "v2"), 0)
        entry = self.load()[key]
        self.assertEqual((entry["version"], entry["reason"], entry["first_seen"]), ("v2", "title", "2026-01-02"))

    def test_recheck_only_after_version_change(self):
        dropped_jobs.record_drops(self.path, [drop("skills"), drop("title", title="Data Engineer")], "v1")
        self.assertEqual(dropped_jobs.due_for_recheck(self.path, "v1"), [])
        due = dropped_jobs.due_for_recheck(self.path, "v2")
        self.assertEqual(sorted(d["title"] for d in due), ["Data Engineer", "Platform Engineer"])
        dropped_jobs.mark_rechecked(self.path, [d["key"] for d in due], "v2")
        # Re-check exactly once: a second call under the same settings returns nothing.
        self.assertEqual(dropped_jobs.due_for_recheck(self.path, "v2"), [])
        self.assertEqual({e["version"] for e in self.load().values()}, {"v2"})

    def test_location_and_sponsorship_drops_never_rechecked(self):
        dropped_jobs.record_drops(self.path, [
            drop("location", title="A"), drop("sponsorship", title="B"), drop("skills", title="C"),
        ], "v1")
        self.assertEqual([d["title"] for d in dropped_jobs.due_for_recheck(self.path, "v2")], ["C"])

    def test_unknown_reason_is_rejected(self):
        with self.assertRaises(ValueError):
            dropped_jobs.record_drops(self.path, [drop("vibes")], "v1")
        self.assertFalse(self.path.exists())

    def test_mark_rechecked_ignores_unknown_keys(self):
        dropped_jobs.record_drops(self.path, [drop()], "v1")
        dropped_jobs.mark_rechecked(self.path, ["nope_nothing"], "v2")
        self.assertEqual({e["version"] for e in self.load().values()}, {"v1"})

    def test_clear_removes_only_the_given_keys_and_counts_them(self):
        dropped_jobs.record_drops(self.path, [drop(title="A"), drop(title="B")], "v1")
        keys = [e["key"] for e in self.load().values()]
        self.assertEqual(dropped_jobs.clear(self.path, [keys[0], "nope_nothing"]), 1)
        self.assertEqual(list(self.load()), [keys[1]])

    def test_clear_on_missing_file_or_no_match_writes_nothing(self):
        self.assertEqual(dropped_jobs.clear(self.path, ["x"]), 0)
        self.assertFalse(self.path.exists())
        dropped_jobs.record_drops(self.path, [drop()], "v1")
        before = self.path.stat().st_mtime_ns
        self.assertEqual(dropped_jobs.clear(self.path, ["nope"]), 0)
        self.assertEqual(self.path.stat().st_mtime_ns, before)


if __name__ == "__main__":
    unittest.main()
