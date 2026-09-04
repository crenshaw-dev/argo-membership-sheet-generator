---
name: argo-membership-meeting-sheet
description: >-
  Regenerate the Argoproj membership meeting spreadsheet from GitHub issues and
  LFX Insights maintainer audit data. Use when preparing for a quarterly
  membership meeting, updating argoproj-membership-requests.tsv, checking
  demotion candidates, or when the user asks to refresh the membership sheet.
---

# Argoproj membership meeting sheet

Instructions for any agent working in this repository.

## Goal

Produce a tab-delimited sheet (`argoproj-membership-requests.tsv`) for the
Argoproj membership meeting. Column layout matches `sample` in the repo root.

**Always use the script** — do not hand-build rows.

## Quick start

From the repo root:

```bash
python3 fetch_argoproj_requests.py --audit-inactive-approvers
```

Default output: `argoproj-membership-requests.tsv`.

For a membership meeting, **include `--audit-inactive-approvers`** so Approvers
with zero PR reviews in the rolling 12-month window are appended as audit rows.

## Prerequisites

1. **GitHub token** (recommended): create `.env` in the repo root (gitignored):

   ```
   GITHUB_TOKEN=ghp_...
   ```

   Used for higher API rate limits and GitHub profile `company` → **Organization**
   column. If the token is expired (401), the script retries without auth for
   public issue data; profile lookups may be incomplete.

2. **Network**: script calls GitHub API, raw `MAINTAINERS.md`, and LFX Insights.
   On macOS with corporate SSL inspection, the script falls back to `curl` when
   Python SSL verification fails.

## What the script fills automatically

| Column | Source |
|--------|--------|
| Name, GitHub | Issue title / `### GitHub Username` |
| Organization | GitHub profile `company` field |
| Project | `### Sub-project(s)` checklist or Argo subproject mentions in body |
| Current Role | MAINTAINERS.md Project Roles when listed; else inferred from promotion ladder for new applicants |
| Proposed Role | Issue title / membership label |
| Issue Link | GitHub issue URL |
| Sponsored By Lead / Other | `### Lead Sponsor(s)` + `### Other Sponsors`, or `### Sponsors` |
| Status | Issue state (`Open` / `Closed`) |

**Maintainer audit rows** (`Status` = `Maintainer audit`):

- Parsed from active **`## Maintainers`** table in
  [MAINTAINERS.md](https://github.com/argoproj/argoproj/blob/main/MAINTAINERS.md)
- Only rows whose **Project Roles** contain `Approver`
- LFX check: zero `pull_request-reviewed` in the date window → **Meets Rubric**
  `No`, **Red Flags** explains the window; **Issue Link** points at MAINTAINERS.md

## Columns left for humans at the meeting

Fill during or after the meeting in the spreadsheet tool:

- **Meets Rubric** — for issue rows (audit rows set `No` when flagged)
- **Red Flags** — concerns beyond the automated audit
- **Decision** — e.g. Member, Reviewer, Approver, Defer, Alum

Do not overwrite automated data unless correcting an error.

## LFX Insights (approver review audit)

- **Endpoint** (current):  
  `https://insights.linuxfoundation.org/api/widget/contributors/contributor-leaderboard`
- **Params**: `project=argo`, `platform=github`,
  `activityType=pull_request-reviewed`, `startDate`, `endDate`,
  `includeCollaborations=false`
- **Default window**: rolling last 365 days UTC (`--lfx-start-date` /
  `--lfx-end-date` override)

The old path `/api/project/argo/contributors/contributor-leaderboard` returns
404 — do not use it.

**Interpretation**: audit targets **current Approvers** in MAINTAINERS only.
People demoted to Reviewer since a prior run will not appear even if LFX shows
0 reviews. Lowest non-zero counts (e.g. 2 reviews) still pass “at least one.”

## Useful CLI flags

```bash
# Standard meeting run
python3 fetch_argoproj_requests.py --audit-inactive-approvers

# Custom output path
python3 fetch_argoproj_requests.py --audit-inactive-approvers --output meeting.tsv

# Include closed requests
python3 fetch_argoproj_requests.py --state all --audit-inactive-approvers

# Fixed LFX window (match Insights UI)
python3 fetch_argoproj_requests.py --audit-inactive-approvers \
  --lfx-start-date 2025-09-03 --lfx-end-date 2026-09-03
```

## Workflow checklist

```
Meeting sheet progress:
- [ ] Run from repo root: fetch_argoproj_requests.py --audit-inactive-approvers
- [ ] Read stdout: issue count + audit row count
- [ ] Verify argoproj-membership-requests.tsv headers match sample
- [ ] Summarize open requests (issue #, proposed role, sponsors)
- [ ] Summarize audit rows (if any): Approvers with 0 LFX PR reviews
- [ ] Note manual columns still blank for meeting discussion
```

## After generation

1. Report **how many issue rows** vs **audit rows** were written.
2. List **open membership/promotion requests** with issue links.
3. If audit count is 0, note that all **current** MAINTAINERS Approvers had
   ≥1 LFX review in the window (not that every past Approver is still one).
4. Remind user to refresh `GITHUB_TOKEN` in `.env` if 401 warnings appeared.

## Troubleshooting

| Symptom | Action |
|---------|--------|
| SSL / certificate errors | Re-run; script uses curl fallback. Ensure `curl` is on PATH. |
| LFX 404 | Verify script uses `/api/widget/contributors/contributor-leaderboard`. |
| Empty Organization | Refresh `.env` token or accept unauthenticated limits. |
| Missing sponsors | Issue body may use placeholders; open Issue Link to verify. |

## References

- Issue list: https://github.com/argoproj/argoproj/issues (labels
  `type/membership-request`, `type/promotion-request`)
- Role definitions: https://github.com/argoproj/argoproj/blob/main/community/membership.md
- LFX project: https://insights.linuxfoundation.org/project/argo
- Column template: `sample` in repo root
