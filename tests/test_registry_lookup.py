"""Tests for tools/registry_lookup.py - name lookup over the employer registry."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from registry_lookup import find_boards  # noqa: E402


def _row(ats, board, name, **extra):
    row = {"ats": ats, "board": board, "name": name,
           "careers_url": f"https://example.test/{ats}/{board}",
           "source": "t", "contribution": "t", "added": "2026-01-01"}
    row.update(extra)
    return row


class FindBoardsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _write(self, ats, initial, lines):
        d = self.root / "boards" / ats
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{initial}.ndjson").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_exact_name_match(self):
        self._write("greenhouse", "a", [
            json.dumps(_row("greenhouse", "acme", "Acme Corp")),
            json.dumps(_row("greenhouse", "acmex", "Acme Corp Extra")),
        ])
        got = find_boards(self.root, "Acme Corp")
        self.assertEqual(got, [{"ats": "greenhouse", "board": "acme",
                                "careers_url": "https://example.test/greenhouse/acme"}])

    def test_no_match_returns_empty(self):
        self._write("lever", "a", [json.dumps(_row("lever", "acme", "Acme Corp"))])
        self.assertEqual(find_boards(self.root, "Nobody Inc"), [])

    def test_case_insensitive(self):
        self._write("lever", "a", [json.dumps(_row("lever", "acme", "Acme Corp"))])
        self.assertEqual(len(find_boards(self.root, "  aCMe corp ")), 1)

    def test_malformed_line_is_skipped(self):
        self._write("lever", "a", [
            "{not json",
            "",
            json.dumps([1, 2]),
            json.dumps(_row("lever", "acme", "Acme Corp")),
        ])
        self.assertEqual(len(find_boards(self.root, "Acme Corp")), 1)

    def test_region_and_workday_host_are_returned_when_present(self):
        self._write("workday", "a", [json.dumps(
            _row("workday", "acme/wd3/site", "Acme Corp", workday_host="jobs", region="us"))])
        got = find_boards(self.root, "Acme Corp")[0]
        self.assertEqual(got["workday_host"], "jobs")
        self.assertEqual(got["region"], "us")

    def test_multiple_boards_across_ats(self):
        self._write("lever", "a", [json.dumps(_row("lever", "acme", "Acme Corp"))])
        self._write("ashby", "a", [json.dumps(_row("ashby", "Acme", "ACME CORP"))])
        self.assertEqual(len(find_boards(self.root, "acme corp")), 2)

    def test_missing_boards_dir_returns_empty(self):
        self.assertEqual(find_boards(self.root, "Acme Corp"), [])


if __name__ == "__main__":
    unittest.main()
