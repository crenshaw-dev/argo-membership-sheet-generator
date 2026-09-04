# Argoproj membership sheet generator

Builds a tab-delimited spreadsheet for Argoproj membership meetings from open GitHub requests and optional LFX maintainer audit data.

## Setup

Create a gitignored `.env` in the repo root (optional but recommended):

```
GITHUB_TOKEN=ghp_...
```

Requires Python 3 and `curl` (used as a fallback on some corporate networks).

## Usage

```bash
python3 fetch_argoproj_requests.py --audit-inactive-approvers
```

Writes `argoproj-membership-requests.tsv` (columns match `sample`).

**Issue rows** — open requests labeled `type/membership-request` or `type/promotion-request` on [argoproj/argoproj](https://github.com/argoproj/argoproj/issues), with sponsors, subproject, roles, and organization filled from issue text and GitHub profiles.

**Audit rows** — current **Approvers** in [MAINTAINERS.md](https://github.com/argoproj/argoproj/blob/main/MAINTAINERS.md) with zero `pull_request-reviewed` activity in [LFX Insights](https://insights.linuxfoundation.org/project/argo) over the last 365 days (UTC).

Fill **Meets Rubric**, **Red Flags**, and **Decision** manually during the meeting.

## Options

| Flag | Purpose |
|------|---------|
| `--output PATH` | Output file (default: `argoproj-membership-requests.tsv`) |
| `--state open\|closed\|all` | Which issues to include (default: `open`) |
| `--audit-inactive-approvers` | Append LFX maintainer audit rows |
| `--lfx-start-date` / `--lfx-end-date` | Override the LFX review window (default: rolling 365 days UTC) |

## For agents

See [AGENTS.md](AGENTS.md) and [skills/argo-membership-meeting-sheet/SKILL.md](skills/argo-membership-meeting-sheet/SKILL.md) for the membership-meeting workflow.
