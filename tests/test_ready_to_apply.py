"""tools/ready_to_apply.py: resolve shortlist numbers, write the batch's ready-to-apply files."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import ready_to_apply  # noqa: E402
import shortlist  # noqa: E402

EM_DASH = "—"


def shortlist_text(date, titles):
    rows = [dict(title=t, company=f"Co{i}", location="Bengaluru", url=f"https://x.io/{date}/{i}",
                 score=80 - i, verdict="Good Fit", market="india") for i, t in enumerate(titles, 1)]
    return shortlist.render(rows, date)


class Repo(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "My Repo"  # a space in the path is the normal case
        (self.root / "shortlists").mkdir(parents=True)

    def shortlist(self, name, titles):
        (self.root / "shortlists" / name).write_text(shortlist_text(name[:10], titles), encoding="utf-8")

    def entry(self, n=1, **extra):
        folder = self.root / "documents" / "applications" / f"acme{n}_analyst"
        cv = self.root / "cv" / f"main_acme{n}_analyst.pdf"
        cover = self.root / "cover_letters" / f"cover_acme{n}_analyst.pdf"
        for f in (cv, cover):
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"%PDF")
        base = {"company": f"Acme{n}", "role": "Analyst", "apply_url": f"https://jobs.example.com/{n}",
                "cv_pdf": str(cv), "cover_pdf": str(cover), "folder": str(folder)}
        base.update(extra)
        return base


class ShortlistNumberTests(Repo):
    def test_newest_file_wins_by_date_then_by_suffix_number(self):
        for name in ("2026-12-16.md", "2026-12-17.md", "2026-12-17-2.md", "2026-12-17-10.md", "notes.md"):
            self.shortlist(name, [name])
        self.assertEqual(ready_to_apply.newest_shortlist(self.root).name, "2026-12-17-10.md")

    def test_a_later_date_beats_a_higher_suffix(self):
        self.shortlist("2026-12-17-3.md", ["old"])
        self.shortlist("2026-12-18.md", ["new"])
        self.assertEqual(ready_to_apply.newest_shortlist(self.root).name, "2026-12-18.md")

    def test_numbers_map_to_title_company_and_apply_url(self):
        self.shortlist("2026-12-17.md", ["First Role", "Second [Role] | odd"])
        found, missing = ready_to_apply.resolve_numbers(self.root, [2, 1, 9])
        self.assertEqual(found[1], {"number": 1, "title": "First Role", "company": "Co1",
                                    "apply_url": "https://x.io/2026-12-17/1"})
        self.assertEqual(found[2]["title"], "Second [Role] | odd")
        self.assertEqual(missing, [9])

    def test_a_warning_marker_is_not_part_of_the_title(self):
        rows = [dict(title="Flagged", company="Co", url="https://x.io/f", score=70, verdict="Good Fit",
                     guard="suspicious text found")]
        (self.root / "shortlists" / "2026-12-17.md").write_text(shortlist.render(rows, "2026-12-17"),
                                                                encoding="utf-8")
        found, _ = ready_to_apply.resolve_numbers(self.root, [1])
        self.assertEqual(found[1]["title"], "Flagged")

    def test_no_shortlist_file_is_reported(self):
        with self.assertRaises(FileNotFoundError):
            ready_to_apply.resolve_numbers(self.root, [1])

    def test_cli_resolve_prints_json(self):
        self.shortlist("2026-12-17.md", ["First Role"])
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "ready_to_apply.py"), "resolve",
                               "--root", str(self.root), "1", "4"], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["shortlist"], "shortlists/2026-12-17.md")
        self.assertEqual(out["jobs"][0]["title"], "First Role")
        self.assertEqual(out["missing"], [4])


class ResolveInputTests(Repo):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(ROOT / "tools" / "ready_to_apply.py"), "resolve",
                               "--root", str(self.root), *args], capture_output=True, text=True, timeout=60)

    def test_repeated_numbers_are_resolved_once(self):
        self.shortlist("2026-12-17.md", ["A", "B"])
        proc = self.run_cli("2", "2", "1", "2", "7", "7")
        out = json.loads(proc.stdout)
        self.assertEqual([j["number"] for j in out["jobs"]], [2, 1])
        self.assertEqual(out["missing"], [7])
        found, missing = ready_to_apply.resolve_numbers(self.root, [1, 1, 9, 9])
        self.assertEqual((list(found), missing), ([1], [9]))

    def test_bad_numbers_exit_2_and_no_shortlist_exits_1(self):
        self.shortlist("2026-12-17.md", ["A"])
        for bad in ("abc", "0", "-1"):
            self.assertEqual(self.run_cli(bad).returncode, 2, bad)
        for f in (self.root / "shortlists").glob("*.md"):
            f.unlink()
        self.assertEqual(self.run_cli("1").returncode, 1)

    def test_out_saves_the_json_for_the_liveness_check(self):
        self.shortlist("2026-12-17.md", ["A"])
        out = self.root / "resolved.json"
        proc = self.run_cli("1", "--out", str(out))
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), json.loads(proc.stdout))


class WriteBatchTests(Repo):
    def test_dollar_and_backtick_in_a_link_are_encoded(self):
        e = self.entry(1, apply_url="https://x.io/a$(id)`b`")
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        text = (self.root / "ready-to-apply.md").read_text(encoding="utf-8")
        self.assertIn("(https://x.io/a%24%28id%29%60b%60)", text)
        self.assertNotIn("$", text)
        self.assertNotIn("`", text)

    def test_an_empty_batch_writes_nothing_and_keeps_the_last_file(self):
        ready_to_apply.write_batch(self.root, [self.entry(1)], "2026-12-17")
        self.assertIsNone(ready_to_apply.write_batch(self.root, [], "2026-12-18"))
        self.assertIn("Acme1", (self.root / "ready-to-apply.md").read_text(encoding="utf-8"))
        entries = self.root / "empty.json"
        entries.write_text("[]", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "ready_to_apply.py"), "write",
                               "--root", str(self.root), "--entries", str(entries), "--date", "2026-12-18"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("nothing was written", proc.stdout)
        self.assertIn("2026-12-17", (self.root / "ready-to-apply.md").read_text(encoding="utf-8"))

    def test_write_batch_creates_root_file_and_per_job_apply_md(self):
        entries = [self.entry(1), self.entry(2)]
        path = ready_to_apply.write_batch(self.root, entries, "2026-12-17")
        self.assertEqual(path, self.root / "ready-to-apply.md")
        text = path.read_text(encoding="utf-8")
        for e in entries:
            self.assertIn(e["company"], text)
            self.assertIn(e["apply_url"], text)
            per_job = Path(e["folder"]) / "APPLY.md"
            self.assertTrue(per_job.is_file(), per_job)
            self.assertIn(e["apply_url"], per_job.read_text(encoding="utf-8"))
        self.assertIn("2026-12-17", text)
        self.assertIn("Nothing has been sent", text)
        self.assertIn("/outcome", text)

    def test_links_are_clickable_markdown(self):
        e = self.entry(1)
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        for text in ((self.root / "ready-to-apply.md").read_text(encoding="utf-8"),
                     (Path(e["folder"]) / "APPLY.md").read_text(encoding="utf-8")):
            self.assertIn("(https://jobs.example.com/1)", text)
            cv_uri = Path(e["cv_pdf"]).resolve().as_uri()
            self.assertIn(f"]({cv_uri})", text)
            self.assertIn("file:///", text)
            self.assertIn("My%20Repo", text)  # the space in the path is encoded, so the link works
            self.assertNotIn("My Repo", text.split("](file://", 1)[1].split(")", 1)[0])

    def test_parentheses_in_a_path_cannot_end_the_link_early(self):
        e = self.entry(1)
        odd = self.root / "cv" / "main (final).pdf"
        odd.write_bytes(b"%PDF")
        e["cv_pdf"] = str(odd)
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        text = (self.root / "ready-to-apply.md").read_text(encoding="utf-8")
        self.assertIn("main%20%28final%29.pdf)", text)

    def test_no_em_dash_in_output(self):
        e = self.entry(1, company=f"Acme {EM_DASH} Global", role=f"Analyst {EM_DASH} Data")
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        for f in (self.root / "ready-to-apply.md", Path(e["folder"]) / "APPLY.md"):
            self.assertNotIn(EM_DASH, f.read_text(encoding="utf-8"), f)

    def test_markdown_in_company_or_role_cannot_form_a_link(self):
        e = self.entry(1, company="Acme [click](https://evil.example)", role="A <b>role</b>")
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        text = (self.root / "ready-to-apply.md").read_text(encoding="utf-8")
        self.assertNotIn("[click](https://evil.example)", text)
        self.assertNotIn("<b>", text)

    def test_a_missing_pdf_is_said_plainly(self):
        e = self.entry(1)
        Path(e["cover_pdf"]).unlink()
        ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        self.assertIn("file not found", (self.root / "ready-to-apply.md").read_text(encoding="utf-8"))

    def test_a_folder_outside_documents_applications_is_refused(self):
        e = self.entry(1, folder=str(self.root / "cv"))
        with self.assertRaises(ValueError):
            ready_to_apply.write_batch(self.root, [e], "2026-12-17")
        e = self.entry(1, folder=str(self.root / "documents" / "applications" / ".." / ".." / "cv"))
        with self.assertRaises(ValueError):
            ready_to_apply.write_batch(self.root, [e], "2026-12-17")

    def test_a_second_batch_replaces_the_root_file(self):
        ready_to_apply.write_batch(self.root, [self.entry(1)], "2026-12-17")
        ready_to_apply.write_batch(self.root, [self.entry(2)], "2026-12-17")
        text = (self.root / "ready-to-apply.md").read_text(encoding="utf-8")
        self.assertIn("Acme2", text)
        self.assertNotIn("Acme1", text)

    def test_cli_write_reads_an_entries_file(self):
        entries = self.root / "entries.json"
        entries.write_text(json.dumps([self.entry(1)]), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "ready_to_apply.py"), "write",
                               "--root", str(self.root), "--entries", str(entries), "--date", "2026-12-17"],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Acme1", proc.stdout)
        self.assertIn("Saved to ready-to-apply.md", proc.stdout)
        self.assertTrue((self.root / "ready-to-apply.md").is_file())


if __name__ == "__main__":
    unittest.main()
