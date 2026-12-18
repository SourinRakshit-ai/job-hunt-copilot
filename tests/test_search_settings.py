"""The owner settings file loads, validates, and versions its matching fields."""

import contextlib
import dataclasses
import io
import re
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import search_settings  # noqa: E402

EXAMPLE = ROOT / "search.example.yml"


class LoadTests(unittest.TestCase):
    def test_loads_example_file(self):
        s = search_settings.load_settings(EXAMPLE)
        self.assertEqual(s.india_cities, ("Bengaluru", "Bangalore"))
        self.assertIn("Remote - India", s.india_remote_labels)
        self.assertEqual(len(s.india_remote_labels), 7)
        self.assertEqual(len(s.abroad_countries), 41)
        self.assertIn("United Arab Emirates", s.abroad_countries)
        self.assertEqual(len(s.abroad_cities), 25)
        self.assertEqual(s.country_aliases["UK"], "United Kingdom")
        self.assertEqual(s.country_aliases["東京"], "Japan")
        self.assertEqual(len(s.country_aliases), 28)
        self.assertEqual(s.skills_core, ())
        self.assertEqual(s.skills_secondary, ())
        self.assertIsNone(s.skills_threshold)
        self.assertEqual(len(s.regional_boards), 11)
        self.assertEqual(s.extra_companies, ())
        self.assertEqual(s.shortlist_min_score, 60)
        self.assertEqual(s.shortlist_max_items, 20)
        self.assertEqual(s.engine_dir, (ROOT / "../scan-engine").resolve())

    def test_example_holds_no_personal_title_lists(self):
        s = search_settings.load_settings(EXAMPLE)
        self.assertLessEqual(len(s.title_block), 3)
        self.assertLessEqual(len(s.title_families), 3)

    def test_missing_key_names_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "search.yml"
            p.write_text("engine_dir: ../scan-engine\n", encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                search_settings.load_settings(p)
            self.assertIn("india_cities", str(cm.exception))

    def test_wrong_type_names_the_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "search.yml"
            text = EXAMPLE.read_text(encoding="utf-8")
            p.write_text(text.replace("shortlist_min_score: 60", "shortlist_min_score: high"),
                         encoding="utf-8")
            with self.assertRaises(ValueError) as cm:
                search_settings.load_settings(p)
            self.assertIn("shortlist_min_score", str(cm.exception))


class SkillsSettingsTests(unittest.TestCase):
    def load(self, **keys):
        text = EXAMPLE.read_text(encoding="utf-8")
        for key, value in keys.items():
            text, n = re.subn(rf"^{key}:.*$", f"{key}: {value}", text, flags=re.MULTILINE)
            self.assertEqual(n, 1, key)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "search.yml"
            p.write_text(text, encoding="utf-8")
            return search_settings.load_settings(p)

    def test_items_may_be_text_or_alias_groups(self):
        s = self.load(skills_core="[SQL, [Power BI, PowerBI]]", skills_secondary="[[RLS, row-level security]]")
        self.assertEqual(s.skills_core, ("SQL", ("Power BI", "PowerBI")))
        self.assertEqual(s.skills_secondary, (("RLS", "row-level security"),))

    def test_alias_group_changes_the_version(self):
        a = self.load(skills_core="[SQL, Power BI]")
        b = self.load(skills_core="[SQL, [Power BI, PowerBI]]")
        self.assertNotEqual(search_settings.settings_version(a), search_settings.settings_version(b))

    def test_bad_shapes_name_the_key(self):
        for bad in ("[[]]", "[[SQL, 3]]", "[3]", "[{a: b}]", "[[[SQL]]]", "SQL"):
            with self.assertRaises(ValueError, msg=bad) as cm:
                self.load(skills_core=bad)
            self.assertIn("skills_core", str(cm.exception))
        with self.assertRaises(ValueError) as cm:
            self.load(skills_secondary="[[ok, 5]]")
        self.assertIn("skills_secondary", str(cm.exception))

    def test_terms_under_two_characters_are_refused(self):
        for bad in ("[R]", "[SQL, C]", "[[Power BI, P]]", '[" "]', '[""]'):
            with self.assertRaises(ValueError, msg=bad) as cm:
                self.load(skills_core=bad)
            self.assertIn("too short", str(cm.exception))
        with self.assertRaises(ValueError):
            self.load(skills_secondary="[R]")
        self.assertEqual(self.load(skills_core="[R&D]").skills_core, ("R&D",))

    def test_threshold_without_core_skills_is_refused(self):
        with self.assertRaises(ValueError) as cm:
            self.load(skills_threshold="0.3")
        self.assertIn("skills_threshold", str(cm.exception))
        self.assertEqual(self.load(skills_core="[SQL]", skills_threshold="0.3").skills_threshold, 0.3)


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.base = search_settings.load_settings(EXAMPLE)

    def test_version_is_12_hex_chars(self):
        v = search_settings.settings_version(self.base)
        self.assertRegex(v, r"^[0-9a-f]{12}$")

    def test_version_changes_when_title_families_change(self):
        other = dataclasses.replace(self.base, title_families=self.base.title_families + ("Data Lead",))
        self.assertNotEqual(search_settings.settings_version(self.base),
                            search_settings.settings_version(other))

    def test_version_ignores_shortlist_size(self):
        other = dataclasses.replace(self.base, shortlist_min_score=90, shortlist_max_items=5)
        self.assertEqual(search_settings.settings_version(self.base),
                         search_settings.settings_version(other))

    def test_version_accepts_a_yaml_date_inside_a_board(self):
        board = yaml.safe_load("name: Acme\nsince: 2026-01-01\n")
        other = dataclasses.replace(self.base, regional_boards=(board,))
        v = search_settings.settings_version(other)
        self.assertRegex(v, r"^[0-9a-f]{12}$")
        self.assertNotEqual(v, search_settings.settings_version(self.base))

    def test_version_ignores_engine_dir(self):
        other = dataclasses.replace(self.base, engine_dir=Path("/elsewhere"))
        self.assertEqual(search_settings.settings_version(self.base),
                         search_settings.settings_version(other))


class SeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.seed = self.root / "title_seed.yml"
        self.seed.write_text(
            "positive:\n- Data Architect\n- word:Fabric\n"
            "negative:\n- Junior\n- word:Intern\n- 'Java '\n- stem:agent\n",
            encoding="utf-8",
        )
        self.out = self.root / "search.yml"

    def test_seed_replaces_both_lists_verbatim(self):
        search_settings.seed_from_title_seed(EXAMPLE, self.seed, self.out)
        s = search_settings.load_settings(self.out)
        self.assertEqual(s.title_families, ("Data Architect", "word:Fabric"))
        self.assertEqual(s.title_block, ("Junior", "word:Intern", "Java ", "stem:agent"))

    def test_seed_leaves_other_settings_unchanged(self):
        search_settings.seed_from_title_seed(EXAMPLE, self.seed, self.out)
        base = search_settings.load_settings(EXAMPLE)
        s = search_settings.load_settings(self.out)
        for name in ("india_cities", "abroad_countries", "abroad_cities", "country_aliases",
                     "shortlist_min_score", "shortlist_max_items"):
            self.assertEqual(getattr(s, name), getattr(base, name), name)

    def test_seed_refuses_to_overwrite(self):
        self.out.write_text("mine\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            search_settings.seed_from_title_seed(EXAMPLE, self.seed, self.out)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "mine\n")

    def test_seed_missing_list_is_an_error(self):
        self.seed.write_text("positive:\n- A\n", encoding="utf-8")
        with self.assertRaises(ValueError) as cm:
            search_settings.seed_from_title_seed(EXAMPLE, self.seed, self.out)
        self.assertIn("negative", str(cm.exception))
        self.assertFalse(self.out.exists())

    def test_cli_init_refuses_existing_search_yml(self):
        self.out.write_text("mine\n", encoding="utf-8")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = search_settings.main(["--init", "--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertEqual(self.out.read_text(encoding="utf-8"), "mine\n")


if __name__ == "__main__":
    unittest.main()
