"""Guards for the onboarding privacy warnings.

/setup writes personal data into tracked files, so a user who pushes the
clone to a public repository publishes it. These tests pin that the warning
lives at the point of decision (the README privacy section and SETUP.md's
clone step, each pointing at SETUP.md section 8's private-remote recipe) and
that /setup checks the origin's visibility BEFORE writing anything, not in
its closing notes.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
README = REPO / "README.md"
SETUP_GUIDE = REPO / "SETUP.md"
SETUP_COMMAND = REPO / ".claude" / "commands" / "setup.md"


def section(text: str, heading: str) -> str:
    """Body of a markdown section up to the next heading of the same level."""
    level = heading.split(" ")[0]
    pattern = re.compile(
        rf"^{re.escape(heading)}\n(.*?)(?=^{level} |\Z)", re.MULTILINE | re.DOTALL
    )
    match = pattern.search(text)
    return match.group(1) if match else ""


class TestPrivacyWarningsAtTheDecisionPoint(unittest.TestCase):
    def assert_warns(self, body: str, where: str):
        self.assertRegex(
            body,
            re.compile(r"private", re.IGNORECASE),
            f"{where} must say to push only to a private repository",
        )
        self.assertRegex(
            body,
            re.compile(r"tracked", re.IGNORECASE),
            f"{where} must say /setup writes your profile into tracked files",
        )
        self.assertRegex(
            body,
            re.compile(r"section 8|§8|#8-", re.IGNORECASE),
            f"{where} must point at SETUP.md section 8's private-remote recipe",
        )

    def test_readme_privacy_section_warns(self):
        body = section(README.read_text(encoding="utf-8"), "## Privacy")
        self.assertIn("tracked by git", body, "sanity: the privacy section names the tracked files")
        self.assert_warns(body, "README privacy section")

    def test_setup_guide_warns_next_to_the_clone_step(self):
        body = section(SETUP_GUIDE.read_text(encoding="utf-8"), "## 2. Clone the repo")
        self.assertIn("git", body, "sanity: the clone step lives in this section")
        self.assertIn("personal data", body)
        self.assert_warns(body, "SETUP.md")


class TestSetupChecksOriginBeforeWriting(unittest.TestCase):
    def test_preflight_exists_and_precedes_profile_generation(self):
        text = SETUP_COMMAND.read_text(encoding="utf-8")
        self.assertIn(
            "git remote get-url origin",
            text,
            "/setup must check where the working copy would publish to",
        )
        preflight_at = text.index("git remote get-url origin")
        writes_at = text.index("## Step 3: Generate Profile Files")
        self.assertLess(
            preflight_at,
            writes_at,
            "the origin check must run before any profile file is written - the "
            "existing Step 4 note fires after everything is already on disk",
        )
        self.assertIn(
            "public",
            text[max(0, preflight_at - 2000) : preflight_at + 2000].lower(),
            "the preflight must be about public visibility, not just remote presence",
        )


if __name__ == "__main__":
    unittest.main()
