# ship-velocity

Turn your merged pull requests into an 8-slide LinkedIn carousel.

![Sample carousel made from demo data](docs/preview.png)

## What it measures

It asks one question: **on the days you build, how much do you ship?**

It counts the pull requests **you opened that were merged**, on the day they merged, in **your** time zone, across as many GitHub repositories as you list. From that it works out:

- **PRs per active day vs per calendar day.** An active day is a day with at least one merge. Comparing the two shows how much you ship when you actually sit down to build.
- **A recent window** (last 90 days by default) next to all time, so a fast recent stretch isn't hidden by a slow year.
- **Your best day, best week and longest streak**, with the PR titles from your best day.
- **A GitHub-style heatmap** of the last 12 months.
- **AI co-author share:** how many of your commits on the default branch carry a `Co-authored-by:` line naming an AI coding agent (Claude, Copilot, Codex, Gemini, Cursor, Devin and others). Merge commits are left out.
- **Lines added, split into code, tests and docs** (optional, `--lines`). Lockfiles, build output, images and other generated files are skipped.

It only reads. It never writes to your repositories.

## Run it

You need Python 3.9 or newer. No packages to install.

```bash
git clone https://github.com/w3b3/ship-velocity
cd ship-velocity

# Try it with made-up data first, no token needed
python3 shipvelocity.py --demo

# Your own repos
python3 shipvelocity.py \
  --repo your-org/web --repo your-org/api \
  --tz America/New_York \
  --name "Your Name" --role "founder-engineer"
```

It finds a token in `GITHUB_TOKEN`, `GH_TOKEN`, or the GitHub CLI (`gh auth login`). Private repos need a token that can read pull requests. Public repos work without one, but GitHub's rate limit is low.

Everything lands in `out/`:

| File | What it is |
|---|---|
| `carousel.html` | 8 slides at 1080 × 1350. Open it in a browser to check it. |
| `carousel.pdf` | Only with `--pdf`. Upload this to LinkedIn as a document post. |
| `summary.md` | The headline numbers and your top 5 days with every PR title, handy for writing the post text. |
| `stats.json` | Every number, if you want your own charts. |

### Getting the PDF

- `--pdf` uses [WeasyPrint](https://weasyprint.org) if it's installed (`pip install weasyprint`), or headless Chrome/Chromium if it finds one.
- Or open `out/carousel.html` in Chrome, Print, Save as PDF. The page size is already set to 1080 × 1350 with no margins.

### Options

| Option | Default | What it does |
|---|---|---|
| `--repo owner/name` | | Repository to count. Repeat it for each repo. |
| `--author LOGIN` | token's user | Whose pull requests count. |
| `--tz ZONE` | your computer's | Time zone for day boundaries, like `Europe/Lisbon`. |
| `--days N` | 90 | Size of the recent window. |
| `--end YYYY-MM-DD` | yesterday | Last day counted, so today's half-day doesn't drag the average. |
| `--name`, `--role`, `--handle` | from GitHub | What the slides say about you. |
| `--how-title` | "I build with AI agents." | Headline of slide 7. |
| `--cta`, `--cta-sub`, `--pitch` | Comment “SCRIPT” | The call to action and an optional closing line on slide 8. |
| `--lines` | off | Clone each repo and count lines added in the recent window. Slower. |
| `--email REGEX` | all authors | With `--lines`, only count commits from these emails. |
| `--pdf` | off | Also write `carousel.pdf`. |
| `--demo` | off | Use made-up data. |

## The slides

1. The cover: PRs merged in the recent window.
2. The hypothesis, with all-time totals.
3. The 12-month heatmap, active days, days with 10+ PRs, the busiest day.
4. Per calendar day vs per active day, all time and recent.
5. PRs per repository.
6. Your best day, that week's total, and what shipped.
7. How you work: pull requests, AI co-authors, tests.
8. The call to action.

The sample in [`docs/sample`](docs/sample) was made with `--demo`, so all of its numbers are invented.

## Keep it honest

The numbers hold up because the rules are simple and stated on the slides: only merged PRs you opened, counted once, on the day they merged. If you work with AI agents, the co-author share is there so nobody has to guess. Run the tests with `python3 -m unittest discover -s tests`.

## License

MIT
