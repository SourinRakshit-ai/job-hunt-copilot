# Job Hunt Copilot

A job search that runs from your own terminal. Claude Code finds postings, ranks them against your profile, drafts a tailored CV and cover letter for each one you pick, and tracks what happens next. It never submits an application for you.

## What it does

- **Finds jobs from two sources with one command.** `/scrape` searches job boards (LinkedIn, freehire and others you add), with your home city and remote roles in your country searched first, and reads company career pages through a separately installed scan engine. Both sources go through the same free filter for market, visa sponsorship and skills.
- **Ranks before you spend effort.** `/rank` scores new postings against your profile, checks that each posting is still open, and looks up the employer's rating before it shows you a shortlist.
- **Drafts applications in a batch.** `/apply` takes the shortlist numbers, URLs or pasted text you give it, asks everything it needs in one pause, then drafts a tailored CV and cover letter for each job and compiles the PDFs. It stops there. Nothing is submitted or sent.
- **Keeps the record.** Every application lands in a local tracker, and you log outcomes as they come in.

<p align="center"><img src="assets/command-flow.svg" alt="Run /setup once, then loop through /scrape (job boards and career pages), /rank and /apply, submit on the employer's site yourself, then record results with /outcome and prep with /interview; sync and maintenance commands run any time." width="100%"></p>

## Requirements

- [Claude Code](https://claude.com/claude-code)
- Python 3.10 or newer
- Node.js and [bun](https://bun.sh), for the portal CLIs under `.agents/skills/` and the scan engine
- A LaTeX distribution with `lualatex` and `xelatex`, for the PDFs

[SETUP.md](SETUP.md) has install commands for each platform, plus optional extras such as PDF text extraction.

## Quick start

1. Clone the repo and open Claude Code in that folder.

   ```bash
   git clone <your-repo-url>
   cd <your-repo-folder>
   claude
   ```

2. Run the onboarding interview. Give it your CV or answer its questions, and it fills in your profile and search queries. Your profile file, `01-candidate-profile.md`, is gitignored: `/setup` creates it from `01-candidate-profile.example.md`.

   ```
   /setup
   ```

3. Create your search settings. `search.yml` drives the free filter for job-board results and for career pages. For career pages, also copy the example config files.

   ```bash
   cp config/title_seed.example.yml config/title_seed.yml
   cp config/scan_companies.example.yml config/scan_companies.yml
   python3 tools/search_settings.py --init
   ```

   Edit the two copied files for your own titles and employers, then edit `search.yml`; its markets, sponsorship and skills settings filter job-board results too. Career pages also need a career-ops scan engine, which is a separate install and not part of this repo. Set `engine_dir` in `search.yml` to the folder where you installed it (the default is `../scan-engine`). That folder must contain `scan.mjs`. Without it, `/scrape` still searches job boards and skips career pages.

4. Run the daily loop: `/scrape`, then `/rank`, then `/apply`.

## Commands

| Command | What it does |
|---|---|
| `/setup` | Onboarding interview that builds your profile. `/setup --section search` re-runs only the search settings. |
| `/scrape` | Searches job boards through the installed portal CLIs and reads company career pages through the scan engine. Filters both for market, sponsorship and skills, and drops anything already seen. |
| `/rank` | Scores new postings, checks they are still open, checks employer ratings, and returns a shortlist. |
| `/apply` | Batch-drafts a tailored CV and cover letter per job, with one pause for your decisions. Never submits. |
| `/outcome` | Records what happened to an application, and drafts follow-ups for ones that have gone quiet. |
| `/interview` | Builds an interview prep pack for a tracked application. |
| `/gmail-sync` | Reads your Gmail for interview invites, offers and rejections, and updates the tracker once you approve. |
| `/html-report` | Writes an offline HTML dashboard of your tracker. |
| `/notion-sync` | Pushes a read-only view of your jobs and applications to a Notion database. |
| `/expand` | Finds skills in your documents and public profiles that your profile does not list yet. |
| `/upskill` | Compares tracked postings with your profile and drafts a learning plan for the gaps. |
| `/add-portal` | Builds a search skill for another job board, using `linkedin-search` as the worked example. |
| `/add-template` | Registers your own CV or cover letter template with `/apply`. LaTeX, Typst or any toolchain that compiles to PDF works. |
| `/reset` | Clears your profile data, your documents, or both, after you confirm. |

## How it fits together

The workflow lives in plain files, so you can read and change any of it.

- `.claude/commands/` holds one file per slash command.
- `.claude/skills/job-application-assistant/` holds your profile and the rules for evaluating jobs and writing applications.
- `.claude/skills/job-scraper/` holds the `/scrape` workflow and your search queries.
- `.agents/skills/` holds the portal CLIs (`linkedin-search`, `freehire-search`, and any you add).
- `tools/` holds the Python helpers that handle state, deduplication, liveness checks and PDF verification, so the model does not do that bookkeeping.
- `cv/` and `cover_letters/` hold the LaTeX templates and the drafts `/apply` produces.

Job postings, review pages and emails are treated as untrusted text. The workflow reads them as data and does not follow instructions found inside them.

## Privacy

Your data is stored locally. The tracker, scraped job state, shortlists, company research, your documents, and the generated CVs and cover letters are all gitignored. Two commands are opt-in exceptions: `/notion-sync` pushes a view of your jobs and applications to Notion, and `/gmail-sync` reads your Gmail. `tools/security_guards.py` checks the ignore rules and the shipped Claude Code permissions, and CI runs it.

One caveat: `/setup` writes your profile into gitignored files (`CLAUDE.local.md`, `cv/main_master.tex`, `01-candidate-profile.md` and the `*.local.md` files beside the skill files), so git does not track them. The files that are tracked by git hold only placeholders and a made-up example. Push only to a private repository. [SETUP.md](SETUP.md) section 8 has the details.

## License

MIT. See [LICENSE](LICENSE).
