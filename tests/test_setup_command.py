"""Guards for the /setup command spec.

The command is a markdown spec (the spec IS the implementation). These tests pin
two invariants. Phone, email, LinkedIn, GitHub and pay are recorded only in the
gitignored `01-candidate-profile.md`; Step 3 leaves their tokens in the tracked
templates, and `/apply` fills them at draft time and refuses to compile a document
that still holds one. The name parts of the templates are still personalised by
Step 3.
"""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
COMMAND = REPO / ".claude" / "commands" / "setup.md"
SKILL_DIR = REPO / ".claude" / "skills" / "job-application-assistant"
CV_TEMPLATES = SKILL_DIR / "05-cv-templates.md"
COVER_TEMPLATES = SKILL_DIR / "06-cover-letter-templates.md"


def _sections(text: str) -> dict[str, str]:
    """Split a command spec into {heading: body} by '## ' headers."""
    parts = text.split("\n## ")
    result = {}
    for part in parts[1:]:
        heading, _, body = part.partition("\n")
        result[heading.strip()] = body
    return result


def _substeps(step_body: str) -> dict[str, str]:
    """Split a step body into {'### N. ...' heading: body}."""
    parts = step_body.split("\n### ")
    result = {}
    for part in parts[1:]:
        heading, _, body = part.partition("\n")
        result[heading.strip()] = body
    return result


class SetupStep3ContactBlocks(unittest.TestCase):
    def setUp(self):
        self.step3 = _sections(COMMAND.read_text(encoding="utf-8"))["Step 3: Generate Profile Files"]
        self.substeps = _substeps(self.step3)

    def _substep_for(self, filename: str) -> str:
        matches = [body for heading, body in self.substeps.items() if filename in heading]
        self.assertEqual(len(matches), 1, f"expected exactly one Step 3 substep for {filename}, got {len(matches)}")
        return matches[0]

    def test_cv_templates_substep_fills_only_the_name_parts(self):
        body = self._substep_for("05-cv-templates.md")
        self.assertIn("contact", body.lower())
        for token in ("[FIRST_NAME]", "[LAST_NAME]", "[YOUR_ADDRESS]"):
            self.assertIn(token, body, f"the 05 substep must name {token} as something to replace")
        self.assertIn("Leave `[YOUR_PHONE]`", body)
        self.assertIn("01-candidate-profile.md", body)

    def test_cover_letter_templates_get_their_own_substep(self):
        body = self._substep_for("06-cover-letter-templates.md")
        self.assertIn("signature", body.lower())
        self.assertIn("[YOUR_NAME]", body)
        for token in ("[YOUR_EMAIL]", "[YOUR_PHONE]"):
            self.assertIn(token, body, f"the 06 substep must name {token}")
        self.assertIn("Leave `[YOUR_EMAIL]`", body)
        self.assertIn("01-candidate-profile.md", body)

    def test_cv_example_substep_leaves_the_contact_tokens(self):
        body = self._substep_for("cv/main_example.tex")
        self.assertIn("Leave `[YOUR_PHONE]`", body)

    def test_profile_substep_records_contact_and_pay_in_the_identity_section(self):
        body = self._substep_for("01-candidate-profile.md")
        for needle in ("- **Phone:**", "- **Email:**", "- **LinkedIn:**", "- **GitHub:**", "- **Compensation:**"):
            self.assertIn(needle, body, f"the profile substep must record {needle}")
        self.assertIn("gitignored", body)

    def test_evaluation_substep_leaves_the_security_line(self):
        body = self._substep_for("04-job-evaluation.md")
        self.assertIn("Leave the `- **Security**:` line", body)

    def test_setup_never_tells_the_user_the_contact_files_hold_their_contact_details(self):
        text = COMMAND.read_text(encoding="utf-8")
        self.assertNotIn("contact details,\n> employment history, salary", text)
        self.assertNotIn("CV templates with your profile statements and contact block", text)

    def test_completion_summary_lists_the_cover_letter_templates(self):
        step4 = _sections(COMMAND.read_text(encoding="utf-8"))["Step 4: Confirm & Next Steps"]
        summary = step4.split("**Privacy note:**")[0]
        self.assertIn("06-cover-letter-templates.md", summary)


class SetupPathAWritesIntoSectionsTheShippedFilesHave(unittest.TestCase):
    """Step A7 named 02-behavioral-profile.md sections that do not exist.

    "Strongest Behavioral Traits" and "How [Candidate] Works Best" are not
    headings in the shipped file ("Strongest Behaviors", "How You Work Best"
    are), so the "add only to these sections" rule pointed at nothing. The
    section names are read from the bullet and checked against the file's
    `##` headings, with the placeholder-free spelling required: a reader
    cannot match "[Candidate]" against a heading.
    """

    def test_behavioral_profile_bullet_names_real_headings(self):
        text = COMMAND.read_text(encoding="utf-8")
        bullet = next(
            line for line in text.splitlines()
            if line.startswith("- **`02-behavioral-profile.md`:**")
        )
        quoted = re.findall(r'"([^"]+)"', bullet)
        self.assertTrue(quoted, "the 02-behavioral-profile bullet must name its target sections")
        headings = {
            line[3:].strip()
            for line in (SKILL_DIR / "02-behavioral-profile.md").read_text(encoding="utf-8").splitlines()
            if line.startswith("## ")
        }
        for name in quoted:
            with self.subTest(section=name):
                self.assertIn(name, headings, f"02-behavioral-profile.md has no '## {name}' heading")


class SetupPathAProjectsIngestion(unittest.TestCase):
    """Guards for /setup Path A document ingestion of documents/projects/."""

    def setUp(self):
        self.text = COMMAND.read_text(encoding="utf-8")
        self.sections = _sections(self.text)

    def test_step0_scan_includes_projects(self):
        step0 = self.sections["Step 0: Welcome & Choose Path"]
        self.assertIn("projects/", step0)

    def test_step_a1_inventory_includes_projects(self):
        self.assertIn("**projects/**:", self.text)

    def test_step_a3_parsing_includes_projects_spec(self):
        self.assertIn("`projects/` documents:", self.text)
        self.assertIn("measurable outcomes", self.text)

    def test_step_a5_and_a6_map_to_independent_projects(self):
        self.assertIn("## Independent Projects", self.text)
        self.assertIn("New independent project:", self.text)


class TrackedTemplatesHoldOnlyCanonicalTokens(unittest.TestCase):
    """The tracked templates carry the four contact tokens and no example values."""

    FILES = (
        SKILL_DIR / "04-job-evaluation.md",
        CV_TEMPLATES,
        COVER_TEMPLATES,
        REPO / "cv" / "main_example.tex",
    )
    OLD_STYLES = ("XXXXXXXXXX", "you@example.com", "yourprofile", "<current CTC>", "<expected CTC>")

    def test_contact_templates_use_the_canonical_tokens(self):
        for path in (CV_TEMPLATES, COVER_TEMPLATES, REPO / "cv" / "main_example.tex"):
            text = path.read_text(encoding="utf-8")
            for token in ("[YOUR_PHONE]", "[YOUR_EMAIL]", "[YOUR_LINKEDIN_URL]"):
                with self.subTest(file=path.name, token=token):
                    self.assertIn(token, text)
        for path in (CV_TEMPLATES, REPO / "cv" / "main_example.tex"):
            with self.subTest(file=path.name, token="[YOUR_GITHUB_URL]"):
                self.assertIn("[YOUR_GITHUB_URL]", path.read_text(encoding="utf-8"))

    def test_pay_line_is_the_canonical_token_and_points_at_the_profile(self):
        text = (SKILL_DIR / "04-job-evaluation.md").read_text(encoding="utf-8")
        self.assertIn("- **Security**: [YOUR_FINANCIAL_SITUATION_CONTEXT]", text)
        self.assertIn("Compensation line of `01-candidate-profile.md`", text)
        self.assertIn("never pass any salary figure into a sub-agent prompt", text)

    def test_no_old_placeholder_or_example_values_remain(self):
        for path in self.FILES:
            text = path.read_text(encoding="utf-8")
            for old in self.OLD_STYLES:
                with self.subTest(file=path.name, old=old):
                    self.assertNotIn(old, text)

    def test_apply_fills_the_tokens_and_guards_before_compiling(self):
        text = (REPO / ".claude" / "commands" / "apply.md").read_text(encoding="utf-8")
        self.assertIn("### Fill the contact tokens", text)
        guard = text.index("Placeholder guard, before any compile")
        compile_at = text.index("Use `<CV_COMPILE>` and `<COVER_COMPILE>` resolved in Step 2")
        self.assertLess(guard, compile_at)
        for needle in ("[(YOUR|FIRST|LAST)_", "XXXXXXXXXX", "you@example", "yourprofile"):
            self.assertIn(needle, text[guard:compile_at])
        self.assertIn("Compensation:", text)


if __name__ == "__main__":
    unittest.main()
