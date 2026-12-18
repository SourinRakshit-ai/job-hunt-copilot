"""Batches of sources: the resume pointer, the settings, and the per-batch engine config."""

import dataclasses
import json
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "tools"))
import engine_config  # noqa: E402
import scan_rotation  # noqa: E402
import search_settings  # noqa: E402

EXAMPLE = ROOT / "search.example.yml"


def example(**changes):
    return dataclasses.replace(search_settings.load_settings(EXAMPLE), **changes)


class SourceListTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "scan_companies.yml").write_text(
            (FIXTURES / "scan_companies.yml").read_text(encoding="utf-8"), encoding="utf-8")

    def test_enabled_sources_are_in_a_stable_order_without_disabled_or_duplicate_ones(self):
        s = example()
        names = [c["name"] for c in engine_config.enabled_sources(s, self.root)]
        self.assertEqual(names, [c["name"] for c in engine_config.enabled_sources(s, self.root)])
        self.assertEqual(len(names), len({n.lower() for n in names}))
        self.assertTrue(names)

    def test_portals_holds_only_the_named_sources(self):
        s = example()
        names = [c["name"] for c in engine_config.enabled_sources(s, self.root)]
        pick = [names[0], names[5], names[-1]]
        written = engine_config.render_portals(s, engine_config.load_companies(self.root), pick)
        self.assertEqual([c["name"] for c in written["tracked_companies"]], pick)

    def test_write_engine_config_can_write_one_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config").mkdir()
            (root / "config" / "scan_companies.yml").write_text(
                (FIXTURES / "scan_companies.yml").read_text(encoding="utf-8"), encoding="utf-8")
            s = example(engine_dir=root / "engine")
            names = [c["name"] for c in engine_config.enabled_sources(s, root)]
            engine_config.write_engine_config(s, root, names[:20])
            written = yaml.safe_load((root / "engine" / "portals.yml").read_text(encoding="utf-8"))
            self.assertEqual([c["name"] for c in written["tracked_companies"]], names[:20])


class PointerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.names = ["a", "b", "c", "d"]

    def test_no_pointer_starts_at_the_first_source(self):
        self.assertEqual(scan_rotation.start_index(self.root, self.names), 0)

    def test_a_saved_source_is_where_the_next_scan_starts(self):
        scan_rotation.save(self.root, "c", [], 0)
        self.assertEqual(scan_rotation.start_index(self.root, self.names), 2)

    def test_removing_two_sources_at_the_resume_point_resumes_at_the_next_one_in_name_order(self):
        scan_rotation.save(self.root, "c", [], 0)
        self.assertEqual(scan_rotation.start_index(self.root, ["a", "d", "e"]), 1)  # b and c are gone: d
        self.assertEqual(scan_rotation.start_index(self.root, ["a", "b"]), 0)  # nothing sorts after c: new pass

    def test_a_pointer_with_no_source_restarts_at_the_first(self):
        path = self.root / "job_scraper"
        path.mkdir()
        (path / "scan_rotation.json").write_text(json.dumps({"suspects": []}), encoding="utf-8")
        self.assertEqual(scan_rotation.start_index(self.root, self.names), 0)

    def test_a_damaged_or_old_style_pointer_restarts_at_the_first(self):
        path = self.root / "job_scraper"
        path.mkdir()
        for text, damaged in (("{not json", True), (json.dumps({"next_group": 1, "groups": 3}), False),
                              (json.dumps([1]), True)):
            (path / "scan_rotation.json").write_text(text, encoding="utf-8")
            self.assertEqual(scan_rotation.start_index(self.root, self.names), 0)
            self.assertEqual(scan_rotation.load_state(self.root),
                             {"suspects": [], "progress": 0, "scans": 0, "held": False, "damaged": damaged})

    def test_suspect_groups_round_trip_and_bad_ones_are_dropped(self):
        scan_rotation.save(self.root, "b", [{"names": ["x", "y"], "fails": 1, "tried": 0}], 7)
        got = scan_rotation.load_state(self.root)
        self.assertEqual(got["suspects"], [{"names": ["x", "y"], "fails": 1, "tried": 0, "scan": 0}])
        self.assertEqual(got["progress"], 7)
        path = self.root / "job_scraper" / "scan_rotation.json"
        path.write_text(json.dumps({"suspects": [{"names": []}, {"names": [1]}, "x"]}), encoding="utf-8")
        self.assertEqual(scan_rotation.load_state(self.root)["suspects"], [])
        self.assertTrue(scan_rotation.load_state(self.root)["damaged"])

    def test_a_bad_scan_count_with_suspects_marks_the_file_damaged_and_resets_it(self):
        path = self.root / "job_scraper"
        path.mkdir()
        group = [{"names": ["x"], "fails": 2, "tried": 0, "scan": 50}]
        for bad in ("x", None, -3, 2.5, True):
            (path / "scan_rotation.json").write_text(
                json.dumps({"suspects": group, "progress": 4, "scans": bad, "held": True}), encoding="utf-8")
            self.assertEqual(scan_rotation.load_state(self.root),
                             {"suspects": [], "progress": 0, "scans": 0, "held": False, "damaged": True}, bad)
        # No suspects: nothing reads the stamps, so a missing or odd count is no reason to reset.
        (path / "scan_rotation.json").write_text(json.dumps({"suspects": [], "scans": "x"}), encoding="utf-8")
        self.assertFalse(scan_rotation.load_state(self.root)["damaged"])
        (path / "scan_rotation.json").write_text(json.dumps({"suspects": group}), encoding="utf-8")
        self.assertFalse(scan_rotation.load_state(self.root)["damaged"])

    def test_a_held_batch_round_trips_and_an_old_file_has_none(self):
        scan_rotation.save(self.root, "b", [], 3, 2, True)
        self.assertTrue(scan_rotation.load_state(self.root)["held"])
        scan_rotation.save(self.root, "b", [], 3, 2)
        self.assertFalse(scan_rotation.load_state(self.root)["held"])
        (self.root / "job_scraper" / "scan_rotation.json").write_text(
            json.dumps({"next_source": "b", "held": "yes"}), encoding="utf-8")
        self.assertFalse(scan_rotation.load_state(self.root)["held"])

    def test_wrong_types_never_raise(self):
        path = self.root / "job_scraper"
        path.mkdir()
        for text in ('{"suspects": 5}', '{"suspects": [5]}', '{"progress": "x", "suspects": {}}', "null", "[]", "{bad"):
            (path / "scan_rotation.json").write_text(text, encoding="utf-8")
            got = scan_rotation.load_state(self.root)
            self.assertEqual((got["suspects"], got["progress"]), ([], 0), text)

    def test_the_wait_before_a_parked_source_is_tried_again_grows_to_eight_scans(self):
        self.assertEqual([scan_rotation.retry_gap(f) for f in (2, 3, 4, 5, 9)], [2, 4, 8, 8, 8])


class SettingTests(unittest.TestCase):
    def load(self, **edits):
        raw = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
        raw.update(edits)
        for key in [k for k, v in edits.items() if v is None]:
            del raw[key]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "search.yml"
            path.write_text(yaml.safe_dump(raw), encoding="utf-8")
            return search_settings.load_settings(path)

    def test_defaults_are_20_sources_and_10_minutes_when_the_keys_are_missing(self):
        s = self.load(scan_batch_size=None, scan_soft_minutes=None)
        self.assertEqual((s.scan_batch_size, s.scan_soft_minutes), (20, 10))

    def test_bad_values_are_refused(self):
        for key in ("scan_batch_size", "scan_soft_minutes"):
            for bad in (0, -1, 2.5, "3", True):
                with self.assertRaises(ValueError, msg=f"{key} {bad!r}"):
                    self.load(**{key: bad})

    def test_changing_them_does_not_change_the_settings_version(self):
        a, b = example(scan_batch_size=5, scan_soft_minutes=3), example(scan_batch_size=50, scan_soft_minutes=30)
        self.assertEqual(search_settings.settings_version(a), search_settings.settings_version(b))


if __name__ == "__main__":
    unittest.main()
