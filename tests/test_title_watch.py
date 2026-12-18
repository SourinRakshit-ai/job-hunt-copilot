"""New title watch: counting titles outside the owner's families, the every-third-scan report."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import title_watch  # noqa: E402

FAMILIES = ("BI Architect", "word:Fabric", "stem:agent", "VP", "Data + Lead")


class WatchCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.path = self.dir / "job_scraper" / "title_watch.json"

    def record(self):
        return json.loads(self.path.read_text(encoding="utf-8"))


class FamilyMatchTests(unittest.TestCase):
    def test_family_match_not_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "title_watch.json"
            title_watch.note_titles(path, ["Senior BI Architect", "Analytics Lead"], FAMILIES)
            self.assertEqual(list(json.loads(path.read_text(encoding="utf-8"))), ["analytics lead"])

    def test_substring_and_case_and_whitespace(self):
        self.assertTrue(title_watch.matches_family("Principal  bi ARCHITECT II", FAMILIES))
        self.assertFalse(title_watch.matches_family("Analytics Lead", FAMILIES))

    def test_word_prefix_needs_whole_word(self):
        self.assertTrue(title_watch.matches_family("Fabric Engineer", FAMILIES))
        self.assertTrue(title_watch.matches_family("Lead, Fabric", FAMILIES))
        self.assertFalse(title_watch.matches_family("Fabrication Lead", FAMILIES))

    def test_stem_prefix_needs_word_start(self):
        self.assertTrue(title_watch.matches_family("Agentforce Admin", FAMILIES))
        self.assertFalse(title_watch.matches_family("Reagents Chemist", FAMILIES))

    def test_short_acronym_is_a_whole_word(self):
        self.assertTrue(title_watch.matches_family("VP Analytics", FAMILIES))
        self.assertFalse(title_watch.matches_family("Pavpal Analyst", FAMILIES))

    def test_cjk_next_to_acronym_is_an_edge(self):
        self.assertTrue(title_watch.matches_family("VPエンジニア", FAMILIES))

    def test_halfwidth_katakana_is_an_edge_like_the_engine(self):
        self.assertTrue(title_watch.matches_family("AI\uff74\uff9d\uff7c\uff9e\uff86\uff71", ("ai",)))
        self.assertTrue(title_watch.matches_family("AI\ud55c\uad6d", ("ai",)))  # Hangul
        self.assertTrue(title_watch.matches_family("AI\u5de5\u7a0b\u5e08", ("ai",)))  # Han

    def test_prolonged_sound_mark_is_a_word_character_like_the_engine(self):
        self.assertFalse(title_watch.matches_family("AI\u30fc", ("ai",)))

    def test_only_the_combining_block_is_stripped(self):
        # U+0E31 (Thai mark) is outside U+0300-U+036F, so the engine keeps it
        self.assertEqual(title_watch._fold("a\u0e31B  c"), "a\u0e31b c")
        self.assertEqual(title_watch._fold("e\u0301"), "e")

    def test_and_group_needs_every_term(self):
        self.assertTrue(title_watch.matches_family("Lead Data Platform", FAMILIES))
        self.assertFalse(title_watch.matches_family("Data Platform", FAMILIES))

    def test_accents_fold_on_both_sides(self):
        self.assertTrue(title_watch.matches_family("Arquitecto Bi Architect", ("bi architect",)))
        self.assertTrue(title_watch.matches_family("PRODUCCION Lead", ("Producción",)))

    def test_blank_family_matches_nothing(self):
        self.assertFalse(title_watch.matches_family("Anything", ("", "  ", "word:")))


class NoteTitlesTests(WatchCase):
    def test_counts_every_job_and_stores_normalised_title(self):
        title_watch.note_titles(self.path, ["Analytics   Lead", "analytics lead", "ANALYTICS LEAD"],
                                FAMILIES, today="2026-12-16")
        title_watch.note_titles(self.path, ["Analytics Lead"], FAMILIES, today="2026-12-20")
        entry = self.record()["analytics lead"]
        self.assertEqual((entry["count"], entry["last_seen"], entry["status"]),
                         (4, "2026-12-20", "pending"))

    def test_empty_titles_and_reserved_key_are_skipped(self):
        title_watch.note_titles(self.path, ["", "   ", None, "_meta"], FAMILIES)
        self.assertFalse(self.path.exists())

    def test_no_match_means_no_file_write(self):
        title_watch.note_titles(self.path, ["BI Architect"], FAMILIES)
        self.assertFalse(self.path.exists())

    def test_status_survives_new_sightings(self):
        title_watch.note_titles(self.path, ["Analytics Lead"], FAMILIES)
        title_watch.decide(self.path, "Analytics Lead", "ignored")
        title_watch.note_titles(self.path, ["Analytics Lead"], FAMILIES)
        self.assertEqual(self.record()["analytics lead"]["status"], "ignored")

    def test_corrupt_file_raises_value_error(self):
        self.path.parent.mkdir()
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ValueError):
            title_watch.note_titles(self.path, ["Analytics Lead"], FAMILIES)


class ReportTests(WatchCase):
    def seed(self):
        title_watch.note_titles(self.path, ["Beta Lead"] * 2 + ["Alpha Lead"] * 2 + ["Gamma Lead"] * 5,
                                FAMILIES)

    def test_report_every_third_scan(self):
        self.seed()
        self.assertEqual(title_watch.count_scan(self.path), [])
        self.assertEqual(title_watch.count_scan(self.path), [])
        self.assertEqual(title_watch.count_scan(self.path),
                         [("gamma lead", 5), ("alpha lead", 2), ("beta lead", 2)])
        self.assertEqual(self.record()["_meta"]["scans_since_last_report"], 0)
        self.assertEqual(title_watch.count_scan(self.path), [])
        self.assertEqual(self.record()["_meta"]["scans_since_last_report"], 1)

    def test_due_report_is_pure_and_honours_every_and_top(self):
        self.seed()
        before = self.path.read_text(encoding="utf-8")
        self.assertEqual(title_watch.due_report(self.path, 2), [])
        self.assertEqual(title_watch.due_report(self.path, 3, top=2),
                         [("gamma lead", 5), ("alpha lead", 2)])
        self.assertEqual(title_watch.due_report(self.path, 4, every=4, top=1), [("gamma lead", 5)])
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_missing_file_reports_nothing_and_counter_starts(self):
        self.assertEqual(title_watch.due_report(self.path, 9), [])
        title_watch.count_scan(self.path)
        self.assertEqual(self.record(), {"_meta": {"scans_since_last_report": 1}})

    def test_ignored_titles_never_reported_again(self):
        self.seed()
        title_watch.decide(self.path, "Gamma Lead", "ignored")
        for _ in range(2):
            title_watch.count_scan(self.path)
        rows = title_watch.count_scan(self.path)
        self.assertNotIn("gamma lead", [t for t, _ in rows])
        title_watch.note_titles(self.path, ["Gamma Lead"] * 9, FAMILIES)
        for _ in range(3):
            rows = title_watch.count_scan(self.path)
        self.assertNotIn("gamma lead", [t for t, _ in rows])

    def test_accepted_titles_leave_the_report(self):
        self.seed()
        title_watch.decide(self.path, "gamma lead", "accepted")
        self.assertEqual([t for t, _ in title_watch.due_report(self.path, 3)],
                         ["alpha lead", "beta lead"])

    def test_decide_rejects_unknown_title_and_bad_status(self):
        self.seed()
        with self.assertRaises(ValueError):
            title_watch.decide(self.path, "never seen", "ignored")
        with self.assertRaises(ValueError):
            title_watch.decide(self.path, "gamma lead", "pending")
        with self.assertRaises(ValueError):
            title_watch.decide(self.path, "_meta", "ignored")


EXAMPLE = """# Owner settings
markets: [india]

# Titles to keep. Comment stays.
title_families:
  - Analyst   # trailing note
  - Manager

# Skills below.
skills_core: []
"""


class AcceptIntoSettingsTests(WatchCase):
    def write(self, text=EXAMPLE, newline=None):
        path = self.dir / "search.yml"
        with open(path, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)
        return path

    def test_appends_one_line_and_leaves_the_rest_alone(self):
        path = self.write()
        self.assertTrue(title_watch.accept_into_settings(path, "Analytics  Lead"))
        self.assertEqual(path.read_text(encoding="utf-8"),
                         EXAMPLE.replace("  - Manager\n", "  - Manager\n  - analytics lead\n"))

    def test_is_idempotent_and_case_insensitive(self):
        path = self.write()
        title_watch.accept_into_settings(path, "analytics lead")
        once = path.read_bytes()
        self.assertFalse(title_watch.accept_into_settings(path, "Analytics LEAD"))
        self.assertFalse(title_watch.accept_into_settings(path, "manager"))
        self.assertEqual(path.read_bytes(), once)

    def test_keeps_crlf_endings(self):
        path = self.write(EXAMPLE.replace("\n", "\r\n"), newline="")
        title_watch.accept_into_settings(path, "analytics lead")
        data = path.read_bytes()
        self.assertIn(b"  - analytics lead\r\n", data)
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))

    def test_list_at_end_of_file_without_newline(self):
        path = self.write("title_families:\n  - Analyst")
        title_watch.accept_into_settings(path, "analytics lead")
        self.assertEqual(path.read_text(encoding="utf-8"), "title_families:\n  - Analyst\n  - analytics lead\n")

    def test_title_needing_yaml_quoting_stays_one_item(self):
        path = self.write()
        title_watch.accept_into_settings(path, "head: data & ai")
        import yaml
        self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8"))["title_families"][-1],
                         "head: data & ai")

    def test_real_example_settings_file_copy(self):
        path = self.dir / "search.yml"
        shutil.copy(ROOT / "search.example.yml", path)
        before = path.read_text(encoding="utf-8")
        title_watch.accept_into_settings(path, "analytics lead")
        import difflib
        diff = [l for l in difflib.unified_diff(before.splitlines(), path.read_text(encoding="utf-8").splitlines(),
                                                lineterm="", n=0) if l[0] in "+-" and l[:3] not in ("+++", "---")]
        self.assertEqual(diff, ["+  - analytics lead"])

    def test_empty_title_raises_and_leaves_the_file(self):
        path = self.write()
        with self.assertRaises(ValueError):
            title_watch.accept_into_settings(path, "   ")
        self.assertEqual(path.read_text(encoding="utf-8"), EXAMPLE)

    def test_blank_and_comment_lines_inside_the_list(self):
        text = "title_families:\n  - Analyst\n\n  # more\n  - Manager\n\n# after\nx: 1\n"
        path = self.write(text)
        title_watch.accept_into_settings(path, "analytics lead")
        self.assertEqual(path.read_text(encoding="utf-8"),
                         "title_families:\n  - Analyst\n\n  # more\n  - Manager\n  - analytics lead\n\n# after\nx: 1\n")

    def test_empty_key_and_empty_flow_list_become_block_lists(self):
        for head, comment in (("title_families:", ""), ("title_families: []", ""),
                              ("title_families: [] # none yet", " # none yet")):
            path = self.write(f"a: 1\n{head}\n# tail\nb: 2\n")
            self.assertTrue(title_watch.accept_into_settings(path, "analytics lead"))
            self.assertEqual(path.read_text(encoding="utf-8"),
                             f"a: 1\ntitle_families:{comment}\n  - analytics lead\n# tail\nb: 2\n")

    def test_column_zero_dashes_are_a_list(self):
        path = self.write("title_families:\n- Analyst\nb: 2\n")
        title_watch.accept_into_settings(path, "analytics lead")
        self.assertEqual(path.read_text(encoding="utf-8"), "title_families:\n- Analyst\n- analytics lead\nb: 2\n")

    def test_inline_list_is_refused_with_a_clear_message(self):
        path = self.write("title_families: [Analyst]\nb: 2\n")
        with self.assertRaisesRegex(ValueError, "one item per line"):
            title_watch.accept_into_settings(path, "analytics lead")
        self.assertEqual(path.read_text(encoding="utf-8"), "title_families: [Analyst]\nb: 2\n")

    def test_engine_syntax_titles_are_refused(self):
        path = self.write()
        for bad in ("data + lead", "word:fabric", "Stem:agent"):
            with self.assertRaisesRegex(ValueError, "engine syntax"):
                title_watch.accept_into_settings(path, bad)
        self.assertEqual(path.read_text(encoding="utf-8"), EXAMPLE)

    def test_mode_is_kept(self):
        path = self.write()
        path.chmod(0o600)
        title_watch.accept_into_settings(path, "analytics lead")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_symlink_stays_a_link_and_target_is_written(self):
        real = self.dir / "elsewhere"
        real.mkdir()
        target = real / "search.yml"
        target.write_text(EXAMPLE, encoding="utf-8")
        link = self.dir / "search.yml"
        link.symlink_to(target)
        title_watch.accept_into_settings(link, "analytics lead")
        self.assertTrue(link.is_symlink())
        self.assertIn("  - analytics lead\n", target.read_text(encoding="utf-8"))


class CliTests(WatchCase):
    def setUp(self):
        super().setUp()
        self.root = self.dir / "repo"
        (self.root / "job_scraper").mkdir(parents=True)
        self.path = self.root / "job_scraper" / "title_watch.json"
        self.cli = lambda *a: title_watch.main(["--root", str(self.root), *a])

    def settings(self, text=None):
        (self.root / "search.yml").write_text(text or EXAMPLE, encoding="utf-8")

    def status(self, title):
        return self.record()[title]["status"]

    def seed(self, extra=()):
        title_watch.note_titles(self.path, ["Gamma Lead"] * 4 + ["Alpha Lead"] * 3 + ["Beta Lead"] * 2
                                + list(extra), FAMILIES)
        for _ in range(3):
            title_watch.count_scan(self.path)  # the third scan stores the printed report

    def test_numbers_accept_and_ignore_from_one_snapshot(self):
        self.settings()
        self.seed()  # report order: gamma lead, alpha lead, beta lead
        self.assertEqual(self.cli("--accept-number", "1", "3", "--ignore-number", "2"), 0)
        self.assertEqual([self.status(t) for t in ("gamma lead", "alpha lead", "beta lead")],
                         ["accepted", "ignored", "accepted"])
        text = (self.dir / "repo" / "search.yml").read_text(encoding="utf-8")
        self.assertIn("  - gamma lead\n  - beta lead\n", text)

    def snapshot(self):
        return self.path.read_bytes(), (self.root / "search.yml").read_bytes()

    def test_numbers_mean_the_printed_report_after_earlier_decisions(self):
        self.settings()
        self.seed(extra=["Delta Lead"])  # printed: 1 gamma, 2 alpha, 3 beta, 4 delta
        self.assertEqual(self.cli("--accept-number", "1"), 0)
        self.assertEqual(self.cli("--ignore-number", "3"), 0)
        self.assertEqual(self.status("beta lead"), "ignored")
        self.assertEqual(self.status("delta lead"), "pending")
        before = self.snapshot()
        self.assertEqual(self.cli("--accept-number", "1"), 1)  # gamma is already accepted
        self.assertEqual(self.snapshot(), before)

    def test_later_scan_without_a_report_keeps_the_stored_list(self):
        self.settings()
        self.seed()
        shown = self.record()["_meta"]["last_report"]
        title_watch.note_titles(self.path, ["Zeta Lead"] * 9, FAMILIES)
        title_watch.count_scan(self.path)
        self.assertEqual(self.record()["_meta"]["last_report"], shown)

    def test_no_stored_report_is_an_error_and_writes_nothing(self):
        self.settings()
        title_watch.note_titles(self.path, ["Gamma Lead"], FAMILIES)
        before = self.snapshot()
        self.assertEqual(self.cli("--accept-number", "1"), 1)
        self.assertEqual(self.snapshot(), before)

    def test_one_bad_number_writes_nothing(self):
        self.settings()
        self.seed()
        before = self.snapshot()
        self.assertEqual(self.cli("--accept-number", "1", "99"), 1)
        self.assertEqual(self.snapshot(), before)

    def test_contradictory_command_writes_nothing(self):
        self.settings()
        self.seed()
        before = self.snapshot()
        self.assertEqual(self.cli("--accept-number", "1", "--ignore-number", "1"), 1)
        self.assertEqual(self.snapshot(), before)

    def test_title_forms_need_a_pending_title(self):
        self.settings()
        self.seed()
        self.assertEqual(self.cli("--ignore", "Alpha Lead"), 0)
        before = self.snapshot()
        self.assertEqual(self.cli("--accept", "Alpha Lead"), 1)
        self.assertEqual(self.cli("--ignore", "alpha  lead"), 1)
        self.assertEqual(self.snapshot(), before)

    def test_failed_settings_edit_leaves_title_pending(self):
        self.settings("title_families: [Analyst]\n")
        self.seed()
        self.assertEqual(self.cli("--accept-number", "1"), 1)
        self.assertEqual(self.status("gamma lead"), "pending")
        self.assertEqual((self.root / "search.yml").read_text(encoding="utf-8"), "title_families: [Analyst]\n")

    def test_engine_syntax_title_stays_pending(self):
        self.settings()
        title_watch.note_titles(self.path, ["Data + Ops"], ("zzz",))
        self.assertEqual(self.cli("--accept", "Data + Ops"), 1)
        self.assertEqual(self.status("data + ops"), "pending")

    def test_title_form_still_works_and_unknown_title_fails(self):
        self.settings()
        self.seed()
        self.assertEqual(self.cli("--accept", "Gamma Lead"), 0)
        self.assertEqual(self.status("gamma lead"), "accepted")
        self.assertEqual(self.cli("--ignore", "nope"), 1)

    def test_no_arguments_is_a_usage_error(self):
        with self.assertRaises(SystemExit):
            self.cli()


if __name__ == "__main__":
    unittest.main()
