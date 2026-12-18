# Setup Guide

Step-by-step instructions for getting Job Hunt Copilot running.

## 1. Prerequisites

### Claude Code

Install Claude Code (Anthropic's CLI for Claude):

```bash
npm install -g @anthropic-ai/claude-code
```

You'll need an Anthropic API key or a Claude Pro/Team subscription. See the [Claude Code docs](https://docs.anthropic.com/en/docs/claude-code) for details.

### Python

Python 3.10+ is required for the helpers in `tools/` and for `salary_lookup.py`, which `/apply`, `/rank` and `/scrape` run. Check with:

```bash
python3 --version
```

On Windows, `py --version` is often the most reliable check. If your system exposes Python as `python` instead of `python3`, use `python` in the commands below.

### Bun (for job search tools)

The job portal CLIs under `.agents/skills/` (`linkedin-search`, `freehire-search` and any you add with `/add-portal`) are written in TypeScript and run with Bun. Without any, `/scrape` uses WebSearch and Bun is not needed.

- macOS/Linux:

```bash
curl -fsSL https://bun.sh/install | bash
```

- Windows PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -c "irm https://bun.sh/install.ps1 | iex"
```

If you prefer a package manager, `winget install Oven-sh.Bun` also works on Windows.

### LaTeX (for compiling CVs and cover letters)

The generated `.tex` files compile with a minimal LaTeX distribution plus about a dozen packages the templates use: about 220 MB, where a full TeX Live or MacTeX is several GB.

- **macOS and Linux:** [TinyTeX](#macos-and-linux-tinytex), below
- **Windows:** [Basic MiKTeX](#windows-basic-miktex), below

A full TeX Live, MacTeX or MiKTeX you already have works as is; skip to the smoke tests. When a compile hits a package the minimal install lacks (for example one a custom template adds), Claude installs it with `tlmgr` or `mpm` and re-compiles.

The CV compiles with `lualatex` (pdflatex often fails on modern MiKTeX installs with `fontawesome5` font-expansion errors). The cover letter compiles with `xelatex` because `cover.cls` requires `fontspec` for its custom Lato/Raleway fonts.

#### macOS and Linux: TinyTeX

A user-level TinyTeX install avoids a system-wide installer and does not require `sudo`. It installs to `~/Library/TinyTeX` on macOS and `~/.TinyTeX` on Linux, with the binaries in a platform folder under `bin/` (`universal-darwin`, `x86_64-linux`, `aarch64-linux`, ...). This block installs it, puts it on `PATH` for the current window, and appends the same line to your shell's startup file (`~/.zshrc`; for bash, `~/.bashrc` on Linux and your existing login profile on macOS) so new windows find `lualatex` and `xelatex` too:

```bash
curl -fsSL https://yihui.org/tinytex/install-bin-unix.sh -o /tmp/tinytex-install-bin-unix.sh
sh /tmp/tinytex-install-bin-unix.sh "" --no-path
TINYTEX_BIN="$(sh -c 'ls -d "$HOME"/Library/TinyTeX/bin/* "$HOME"/.TinyTeX/bin/* 2>/dev/null | head -n 1')"
case "$SHELL" in
  */zsh) RC="$HOME/.zshrc" ;;
  *) if [ "$(uname)" != Darwin ]; then RC="$HOME/.bashrc"
     elif [ -f "$HOME/.bash_profile" ]; then RC="$HOME/.bash_profile"
     elif [ -f "$HOME/.bash_login" ]; then RC="$HOME/.bash_login"
     else RC="$HOME/.profile"; fi ;;
esac
if [ -d "$TINYTEX_BIN" ]; then
  export PATH="$TINYTEX_BIN:$PATH"
  echo "export PATH=\"$TINYTEX_BIN:\$PATH\"" >> "$RC"
  lualatex --version
else
  echo "TinyTeX bin folder not found: check the installer output above" >&2
  false
fi
```

On a headless Linux server without a desktop, `xelatex` also needs fontconfig: `sudo apt install fontconfig` or your distribution's equivalent.

Then install the template dependencies:

```bash
tlmgr install \
  moderncv fontawesome5 fontawesome6 academicons import luatexbase pgf \
  titlesec textpos xltxtra xunicode cite realscripts needspace setspace
```

For BasicTeX/MacTeX, make sure the TeX binary directory is on `PATH` first (for example via `/Library/TeX/texbin`), then run the same `tlmgr install ...` command.

Quick smoke tests after setup:

```bash
cd cv && lualatex -interaction=nonstopmode -halt-on-error main_example.tex && cd ..

SMOKE_DIR="$(mktemp -d /tmp/ai-job-cover-smoke.XXXXXX)"
cp -R cover_letters/cover.cls cover_letters/OpenFonts "$SMOKE_DIR/"
cat >"$SMOKE_DIR/cover_smoke.tex" <<'EOF'
\documentclass[]{cover}
\begin{document}
\namesection{Test}{Candidate}{test@example.com}
\companyname{Example Company}
\companyaddress{123 Hiring Street\\Example City}
\currentdate{\today}
\lettercontent{Dear Hiring Manager,}
\lettercontent{This smoke test verifies that xelatex can load cover.cls and the bundled fonts.}
\closing{Sincerely,}
\signature{Test Candidate}
\end{document}
EOF
(cd "$SMOKE_DIR" && xelatex -interaction=nonstopmode -halt-on-error cover_smoke.tex)
```

#### Windows: Basic MiKTeX

Use the [Basic MiKTeX](https://miktex.org/download) installer (`basic-miktex-*.exe`). It ships a minimal package set and needs a couple of one-time settings before the stock templates compile.

By default, MiKTeX installs missing packages on demand but pops up a GUI prompt for each one — which blocks non-interactive terminals (including Claude Code's Bash tool). Turn that into a silent auto-install instead:

```powershell
initexmf --admin --set-config-value=[MPM]AutoInstall=1
initexmf --set-config-value=[MPM]AutoInstall=1
```

(Run the first line from an elevated/Admin PowerShell if you installed MiKTeX for all users; the second line covers a per-user install. Only one will apply depending on how you installed it — running both is harmless.)

If you'd rather not rely on on-the-fly installs at all (for example, for a fully offline compile later), pre-install the same package set the TinyTeX section above lists, using MiKTeX's package manager:

```powershell
mpm --admin --install=moderncv --install=fontawesome5 --install=fontawesome6 --install=academicons --install=import --install=luatexbase --install=pgf --install=titlesec --install=textpos --install=xltxtra --install=xunicode --install=cite --install=realscripts --install=needspace --install=setspace
```

Drop `--admin` if MiKTeX is installed for the current user only. If a package name doesn't resolve, `mpm --find=<name>` searches the repository for the correct name.

Quick smoke tests after setup (PowerShell):

```powershell
Set-Location cv; lualatex -interaction=nonstopmode -halt-on-error main_example.tex; Set-Location ..

$SmokeDir = New-Item -ItemType Directory -Path (Join-Path $env:TEMP "ai-job-cover-smoke-$(Get-Random)")
Copy-Item cover_letters\cover.cls, cover_letters\OpenFonts -Destination $SmokeDir -Recurse
@'
\documentclass[]{cover}
\begin{document}
\namesection{Test}{Candidate}{test@example.com}
\companyname{Example Company}
\companyaddress{123 Hiring Street\\Example City}
\currentdate{\today}
\lettercontent{Dear Hiring Manager,}
\lettercontent{This smoke test verifies that xelatex can load cover.cls and the bundled fonts.}
\closing{Sincerely,}
\signature{Test Candidate}
\end{document}
'@ | Set-Content (Join-Path $SmokeDir "cover_smoke.tex")
Push-Location $SmokeDir; xelatex -interaction=nonstopmode -halt-on-error cover_smoke.tex; Pop-Location
```

### Optional: ATS text extraction (pypdf, then pdftotext)

`/apply` runs an ATS parseability check on the compiled CV: it extracts the PDF's text layer and verifies contact details, reading order, and keyword coverage the way an applicant-tracking system sees them.

The default extractor is **pypdf** (BSD, `pip install pypdf`). Poppler `pdftotext` remains an optional fallback:

- **macOS:** `brew install poppler`
- **Debian/Ubuntu:** `sudo apt install poppler-utils`
- **Windows:** `choco install poppler`

If a command still uses `pdftotext -layout`, it must pass `-enc UTF-8` as well. If **neither** extractor is available, `/apply` skips the mechanical check with a warning and falls back to a visual keyword review — everything else works normally.

## 2. Clone the repo

Clone your copy of the repo and open it in Claude Code. Keep the remote **private**: `/setup` (section 4) writes your personal data into gitignored files (`CLAUDE.local.md`, `cv/main_master.tex`, `01-candidate-profile.md` and the `*.local.md` files beside the skill files), so none of it is tracked by git. Anything else you commit and push to a public repository is visible to everyone, so keep the remote private, and see section 8 for how to keep that personal data out of public history. Section 8 has the details.

```bash
gh repo clone <your-github-username>/<your-repo-name>
cd <your-repo-name>
```

To start from a local folder with no remote at all, skip the clone and work in that folder directly. Everything else in this guide works identically either way.

## 3. Check the job portals and install their CLI dependencies

Portal skills live under `.agents/skills/`, one folder per job board. `linkedin-search` and `freehire-search` are already there. To install or reinstall their dependencies, run from the repository root:

```bash
python3 tools/install_portal_clis.py   # Windows: python tools\install_portal_clis.py
```

It runs `bun install` in every portal CLI under `.agents/skills/*/cli/` - discovered, not listed, so a portal you add with `/add-portal` is included on a fresh clone. With no portal installed it does nothing. Every install runs with `--ignore-scripts`, and a CLI whose `package.json` declares an install-time lifecycle script, `trustedDependencies` or `workspaces`, or that has a `bunfig.toml` or `.npmrc` beside it, is skipped and reported rather than run. `--dry-run` shows what it would install.

For zero-dependency portals such as `linkedin-search` and `freehire-search` the install is optional: they run with plain `bun`; `bun install` only pulls TypeScript dev types.

If your job board has no portal yet, generate one with `/add-portal` — it scaffolds the same CLI structure for any public portal and test-runs a live query before registering.

### Optional: the scan engine for career pages in `/scrape`

`/scrape` reads company career pages through a separately installed career-ops scan engine. It is not part of this repo and you install it yourself. Without it, `/scrape` still searches job boards and prints one line saying career pages were skipped.

- `engine_dir` in `search.yml` points at the engine folder. The default is `../scan-engine`, a sibling of this repo.
- The folder must contain `scan.mjs`. `/scrape` skips career pages with a "Career pages skipped" line if it does not.
- `/scrape` writes `portals.yml` and `config/profile.yml` into that folder from your `search.yml` and `config/scan_companies.yml`.

Create the settings files from the shipped examples before the first run:

```bash
cp config/title_seed.example.yml config/title_seed.yml
cp config/scan_companies.example.yml config/scan_companies.yml
python3 tools/search_settings.py --init
```

Edit `config/title_seed.yml` (titles to keep and to drop) and `config/scan_companies.yml` (the employers to read) first, then edit `engine_dir` in the generated `search.yml`. Both `config/` files and `search.yml` are gitignored.

## 4. Run the setup interview

Start Claude Code in the repository:

```bash
claude
```

Then run the onboarding:

```
/setup
```

Claude will offer three paths:

- **Path A (documents folder):** Add your CV, LinkedIn export, diplomas, references, or past applications under `documents/`. Claude reads and cross-references them before proposing profile updates. This is best when you have several source files.
- **Path B (single CV import):** Share one CV/resume by mentioning the file with `@` or pasting the text. Claude extracts it and asks follow-up questions for anything missing.
- **Path C (interview mode):** Answer structured interview questions section by section.

All three paths produce the same result: fully populated profile files.

`01-candidate-profile.md` is gitignored, so a fresh clone does not contain it. `/setup` creates it from `.claude/skills/job-application-assistant/01-candidate-profile.example.md`. To create it yourself first:

```bash
cp .claude/skills/job-application-assistant/01-candidate-profile.example.md .claude/skills/job-application-assistant/01-candidate-profile.md
```

### What gets populated

| File | Content |
|------|---------|
| `CLAUDE.local.md` | Your full candidate profile (gitignored; Claude Code loads it next to `CLAUDE.md`) |
| `01-candidate-profile.md` | Structured education, experience, skills (gitignored, created from the `.example.md` template) |
| `02-behavioral-profile.local.md` | Behavioral assessment (gitignored) |
| `04-job-evaluation.local.md` | Personalized skill match areas and career goals (gitignored) |
| `05-cv-templates.local.md` | Profile statement templates for your background (gitignored) |
| `07-interview-prep.local.md` | STAR examples from your experience (gitignored) |
| `cv/main_master.tex` | Your LaTeX CV with actual details (gitignored; `cv/main_example.tex` stays a made-up example) |
| `search-queries.local.md` | Job search queries for `/scrape` (gitignored) |

### Re-running setup

You can update specific sections later:

```
/setup --section skills
/setup --section experience
/setup --section search
```

The `--section search` option is especially useful as your priorities evolve. It re-runs the search configuration interview and suggests role types you may not have considered based on your full profile.

## 5. Optional: Set up salary benchmarking

If you have salary data (from a union, salary survey, Glassdoor, or personal research):

1. **Option A:** Create `salary_data.json` manually in the repo root (see `tools/README_SALARY_TOOL.md` for the format)
2. **Option B:** Convert from Excel:
   ```bash
   pip install openpyxl
   python3 tools/convert_salary_excel.py path/to/salary-data.xlsx --source "My Salary Data 2025"
   ```

This creates `salary_data.json` which the `/apply` workflow uses for salary benchmarking. If you skip this step, salary lookup is simply omitted.

## 6. Test the workflow

Find a job posting you're interested in, then:

```
/apply https://boards.greenhouse.io/acme/jobs/1234567
```

Or paste the job description directly:

```
/apply [paste job posting text here]
```

Claude will:
1. Evaluate the fit against your profile
2. Ask if you want to proceed
3. Draft a tailored CV and cover letter
4. Have a reviewer agent critique the drafts
5. Revise and present the final output

## 7. Compile your documents

After `/apply` creates the LaTeX files:

```bash
# Bash / zsh / Git Bash
cd cv && lualatex main_<company>_<role>.tex && cd ..
cd cover_letters && xelatex cover_<company>_<role>.tex && cd ..
```

```powershell
# PowerShell
Set-Location cv; lualatex main_<company>_<role>.tex; Set-Location ..
Set-Location cover_letters; xelatex cover_<company>_<role>.tex; Set-Location ..
```

These commands apply to the stock templates (moderncv CV, `cover.cls` cover letter). If you'd rather use your own LaTeX template, run `/add-template`. It captures the template's compile engine, fonts, style rules, and page limit, test-compiles it, and wires it into `/apply`. The stock templates live in `cv/` and `cover_letters/`.

## 8. Keeping your personal data private

`/setup` writes your name, contact details, history and master CV into gitignored files, and the tracked templates keep their placeholders. `tools/security_guards.py` fails if a tracked file carries the identifiers recorded in your gitignored profile. Two rules keep it safe:

1. **Push only to a private repository.** A public repository (or a public fork) shows every commit to everyone. If you want your profile in a remote at all, create a private one:
   ```bash
   gh repo create <your-repo-name> --private --source=. --remote=origin --push
   ```
   Committing locally without pushing is also fine. The genuinely sensitive files (tracker, salary data, `documents/`, application archives) are gitignored and never enter git either way.
2. **Commit your personalization before you pull or switch branches.** An uncommitted working tree is the most common reason `git pull` refuses to merge (`Your local changes ... would be overwritten`).

### Tracking your own directory without editing `security_guards.py`

If your checkout keeps a tracked placeholder under a personal-data ignore rule (for example a `leads/` folder with a `.gitkeep`), `tools/security_guards.py` rejects the `!leads/.gitkeep` negation because it is not in `ALLOWED_IGNORE_NEGATIONS`. Editing that set works, but a local file keeps the reviewed allowlist untouched. List the negation in `.github/security-guards-local.txt`:

```text
# local tracked placeholders
!leads/.gitkeep
```

One negation per line; blank lines and `#` comments are ignored. The file can only *extend* the allowlist: any other line (a plain ignore rule, say) fails the guard, and a negation not listed here or in `ALLOWED_IGNORE_NEGATIONS` still fails. A negation that can re-include files a required personal-data rule ignores fails too, however it is spelled (`!job_search_tracker.csv`, `!**/job_search_tracker.csv`, `!*.png`, `!*`): the guard compares each line with the required rules as patterns. It reads `*`, `**` and `?`; a line with a backslash, a `[class]` or `***`, over 200 characters, or with more than three `**` segments fails unread. Matching ignores case, as a Windows or macOS checkout does. Some reasonable-looking lines fail because a required rule could match them somewhere: a name with no slash matches at any depth (`!fork-notes.md`, `!leads/`), and `!leads/*.md` also matches `leads/.env.md`. So name your own files by their path from the repo root (`!/fork-notes.md`, `!/leads/.gitkeep`). A named file inside an ignored personal-data folder, such as `!documents/applications/notes.md`, is allowed; a file a required rule names itself, such as `!cv/main_acme.tex` or `!/.env.example` (covered by `.env.*`), is not. If the file is absent nothing changes.

## Troubleshooting

### "salary_data.json not found"
This is expected if you haven't set up salary benchmarking. The `/apply` workflow skips this step automatically.

### Job search CLI tools not working
Make sure Bun is installed and you ran `python3 tools/install_portal_clis.py` after adding a portal to `.agents/skills/`. The tools require network access to fetch job listings.

### LaTeX compilation errors
- CV: uses `lualatex` (pdflatex often fails on modern MiKTeX with `fontawesome5` font-expansion errors; lualatex handles the same sources cleanly)
- Cover letter: uses `xelatex` (for custom fonts in `OpenFonts/fonts/`)
- Make sure your LaTeX distribution includes the `moderncv` package

### Fonts not found in cover letter
The cover letter template expects fonts in `cover_letters/OpenFonts/fonts/`. Make sure this directory exists and contains the Lato and Raleway font files.

### Stale `.claude/settings.local.json` from an older clone
Shared Claude Code permissions now live in `.claude/settings.json`: an `allow` list scoped to the exact commands the workflow runs (the `tools/` scripts and `salary_lookup.py`; a portal CLI you add is pre-approved only inside its own skill, so `/scrape`, `/apply` and `/rank` prompt for it until you add its entry here by path, as `/add-portal` describes), an `ask` list that always prompts before the permission-defining files are edited or `git push` runs, and a `deny` list that blocks upload-shaped shell and reads of credential files in every mode. Earlier versions of this repo committed a broader `.claude/settings.local.json` that pre-approved `Bash(curl:*)`, `Bash(python:*)` and `Bash(bun:*)`. If you cloned before that change, git leaves the old file behind in your working copy, and its permissions still apply on top of `settings.json`. Delete it (or trim it to your own personal overrides):

```bash
rm .claude/settings.local.json
```
