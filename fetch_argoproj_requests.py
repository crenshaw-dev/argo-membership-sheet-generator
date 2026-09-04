#!/usr/bin/env python3
"""
Export ArgoProj membership/promotion request issues to a tab-delimited CSV.

The output columns match the structure in the local `sample` file.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, List, Optional, Set, Tuple
from email.message import Message


class _HttpResponse:
    """Minimal response wrapper for urllib or curl-backed GETs."""

    def __init__(self, body: bytes, headers: Message):
        self._body = body
        self.headers = headers

    def read(self) -> bytes:
        return self._body

    def get_content_charset(self, default: str = "utf-8") -> str:
        charset = self.headers.get_content_charset()
        return charset if charset else default

    def __enter__(self) -> "_HttpResponse":
        return self

    def __exit__(self, *args: object) -> None:
        return None


def _is_ssl_cert_error(err: BaseException) -> bool:
    return "CERTIFICATE_VERIFY_FAILED" in str(err)


def _curl_get(req: urllib.request.Request, timeout: int, *, _retried: bool = False) -> _HttpResponse:
    cmd = ["curl", "-fsS", "--max-time", str(timeout), "-D", "-", req.full_url]
    for key, value in req.header_items():
        if key.lower() == "host":
            continue
        cmd.extend(["-H", f"{key}: {value}"])
    try:
        proc = subprocess.run(cmd, capture_output=True, check=True)
    except subprocess.CalledProcessError as err:
        stderr = (err.stderr or b"").decode("utf-8", errors="replace")
        has_auth = any(k.lower() == "authorization" for k, _ in req.header_items())
        if not _retried and has_auth and " 401" in stderr:
            retry = urllib.request.Request(req.full_url)
            for key, value in req.header_items():
                if key.lower() not in ("host", "authorization"):
                    retry.add_header(key, value)
            return _curl_get(retry, timeout, _retried=True)
        raise RuntimeError(f"curl failed for {req.full_url}: {stderr}") from err

    raw = proc.stdout
    sep = raw.find(b"\r\n\r\n")
    if sep == -1:
        sep = raw.find(b"\n\n")
        header_bytes, body = raw[:sep], raw[sep + 2 :]
    else:
        header_bytes, body = raw[:sep], raw[sep + 4 :]

    header_text = header_bytes.decode("utf-8", errors="replace")
    blocks = re.split(r"\r?\n\r?\n", header_text.strip())
    headers = Message()
    for line in blocks[-1].splitlines():
        if ":" in line:
            key, _, value = line.partition(":")
            headers[key.strip()] = value.strip()
    return _HttpResponse(body, headers)


def urlopen_request(req: urllib.request.Request, timeout: int = 120) -> _HttpResponse:
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
        headers = Message()
        for key, value in resp.headers.items():
            headers[key] = value
        return _HttpResponse(resp.read(), headers)
    except urllib.error.URLError as err:
        if not _is_ssl_cert_error(err):
            raise
        return _curl_get(req, timeout)


BASE_API_URL = "https://api.github.com/repos/argoproj/argoproj/issues"
MAINTAINERS_MD_URL = (
    "https://raw.githubusercontent.com/argoproj/argoproj/main/MAINTAINERS.md"
)
MAINTAINERS_MD_GITHUB_URL = (
    "https://github.com/argoproj/argoproj/blob/main/MAINTAINERS.md"
)
LFX_PROJECT_SLUG = "argo"
LFX_LEADERBOARD_URL = (
    "https://insights.linuxfoundation.org/api/widget/contributors/"
    "contributor-leaderboard"
)
LABELS = ("type/membership-request", "type/promotion-request")
COLUMNS = [
    "Name",
    "GitHub",
    "Organization",
    "Project",
    "Current Role",
    "Proposed Role",
    "Issue Link",
    "Sponsored By Lead",
    "Sponsored By Other",
    "Meets Rubric",
    "Red Flags",
    "Decision",
    "Status",
]


# GitHub username after @ (allows typical handles; skips "@<foo>" placeholders).
MENTION_RE = re.compile(r"@([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?)")

# Promotion template: `- [x] Argo CD` under ### Sub-project(s)
CHECKBOX_SUBPROJECT_LINE = re.compile(
    r"^\s*[-*]\s*\[(x|X)\]\s*(.+?)\s*$"
)

# Fallback for membership / freeform text (canonical spelling).
KNOWN_SUBPROJECTS = (
    "Argo CD",
    "Argo Events",
    "Argo Rollouts",
    "Argo Workflows",
)

# Profile company field from GET /users/{login} (employer / affiliation users set on GitHub).
_github_user_company_cache: Dict[str, str] = {}

GITHUB_MD_LINK = re.compile(
    r"\[([^\]]*)\]\(https://github\.com/([^/)]+)", re.IGNORECASE
)


def default_lfx_date_range_iso() -> Tuple[str, str]:
    """Rolling UTC calendar window of ~365 days ending today."""
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=365)
    return start.isoformat(), end.isoformat()


def _public_http_request(url: str, accept: str) -> urllib.request.Request:
    req = urllib.request.Request(url)
    req.add_header("Accept", accept)
    # Some CDNs block Python's default urllib User-Agent with 403.
    req.add_header(
        "User-Agent",
        "argo-membership-sheet-generator/fetch_argoproj_requests (urllib)",
    )
    return req


def http_get_json(url: str) -> Dict:
    """GET JSON (public endpoints; no GitHub token)."""
    req = _public_http_request(url, "application/json")
    with urlopen_request(req, timeout=120) as resp:
        raw = resp.read().decode(resp.get_content_charset())
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise RuntimeError(f"Expected JSON object from {url}")
    return data


def http_get_text(url: str) -> str:
    """GET plain text (e.g. raw MAINTAINERS.md)."""
    req = _public_http_request(url, "text/plain,*/*")
    with urlopen_request(req, timeout=60) as resp:
        return resp.read().decode(resp.get_content_charset())


def affiliation_cell_markdown_to_plain(cell: str) -> str:
    cell = cell.strip()
    if not cell:
        return ""
    match = re.match(r"\[([^\]]+)\]\(([^)]+)\)", cell.strip())
    if match:
        return match.group(1).strip()
    return cell


def normalize_maintainer_roles(roles: str) -> str:
    return re.sub(r"<br\s*/?>", " ", roles, flags=re.IGNORECASE).strip()


def parse_maintainers(md_text: str) -> List[Dict[str, str]]:
    """Rows under ## Maintainers (active maintainers only, all roles)."""
    section_match = re.search(
        r"(?ms)^## Maintainers\s*\n(.*?)(?=^## Alumni\s*$)",
        md_text,
    )
    if not section_match:
        return []
    section = section_match.group(1)
    rows_out: List[Dict[str, str]] = []
    for line in section.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        if re.match(r"^\|[\s\-:]+\|", line):
            continue
        if "Maintainer" in line and "GitHub" in line:
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 5:
            continue
        github_cell = parts[2]
        gm = GITHUB_MD_LINK.search(github_cell)
        if not gm:
            continue
        rows_out.append(
            {
                "name": parts[1].strip(),
                "github": gm.group(2).strip(),
                "roles": parts[3].strip(),
                "affiliation": affiliation_cell_markdown_to_plain(parts[4]),
            }
        )
    return rows_out


def maintainers_by_github(md_text: str) -> Dict[str, Dict[str, str]]:
    return {p["github"].lower(): p for p in parse_maintainers(md_text)}


def parse_maintainers_approvers(md_text: str) -> List[Dict[str, str]]:
    """
    Rows under ## Maintainers with Approver in Project Roles (active maintainers only).
    Returns dicts: name, github, roles, affiliation.
    """
    return [
        p for p in parse_maintainers(md_text) if re.search(r"\bApprover\b", p["roles"])
    ]


def projects_from_maintainer_roles(roles: str) -> str:
    """Map MAINTAINERS role strings to sheet-style Argo subproject labels."""
    picked: List[str] = []
    seen: Set[str] = set()

    def add(label: str) -> None:
        if label not in seen:
            seen.add(label)
            picked.append(label)

    patterns = [
        (r"-\s*CD\b|Argo\s+CD", "Argo CD"),
        (r"-\s*Workflows\b|Argo\s+Workflows", "Argo Workflows"),
        (r"-\s*Events\b|Argo\s+Events", "Argo Events"),
        (r"-\s*Rollouts\b|Argo\s+Rollouts", "Argo Rollouts"),
    ]
    for pattern, label in patterns:
        if re.search(pattern, roles, flags=re.IGNORECASE):
            add(label)

    if re.search(r"helm-chart|helm chart", roles, flags=re.IGNORECASE):
        add("argo-helm scope")

    return ", ".join(picked)


def fetch_lfx_pr_review_counts(
    project_slug: str,
    start_date: str,
    end_date: str,
    page_size: int = 200,
) -> Dict[str, int]:
    """
    GitHub login -> count of pull_request-reviewed activities (LFX Insights).

    Uses contributor-leaderboard across all pages.
    """
    base = LFX_LEADERBOARD_URL
    counts: Dict[str, int] = {}
    offset = 0
    total = None

    while True:
        params = {
            "project": project_slug,
            "platform": "github",
            "activityType": "pull_request-reviewed",
            "startDate": start_date,
            "endDate": end_date,
            "offset": str(offset),
            "limit": str(page_size),
            "includeCollaborations": "false",
        }
        url = f"{base}?{urllib.parse.urlencode(params)}"
        payload = http_get_json(url)
        meta = payload.get("meta") or {}
        if total is None:
            total = int(meta.get("total") or 0)
        data = payload.get("data") or []
        for row in data:
            raw_n = row.get("contributions")
            try:
                n = int(raw_n) if raw_n is not None else 0
            except (TypeError, ValueError):
                n = 0
            handles = row.get("githubHandleArray") or []
            for h in handles:
                if not isinstance(h, str):
                    continue
                key = h.strip().lower()
                if not key:
                    continue
                counts[key] = max(counts.get(key, 0), n)

        offset += len(data)
        if not data or offset >= (total or 0):
            break

    return counts


def build_inactive_approver_audit_rows(
    start_date: str,
    end_date: str,
    md_text: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Rows for Approvers in MAINTAINERS with 0 LFX PR reviews in the date window."""
    if md_text is None:
        md_text = http_get_text(MAINTAINERS_MD_URL)

    approvers = parse_maintainers_approvers(md_text)
    review_counts = fetch_lfx_pr_review_counts(LFX_PROJECT_SLUG, start_date, end_date)

    audit_rows: List[Dict[str, str]] = []
    window_note = (
        f"LFX Insights activity=pull_request-reviewed (project={LFX_PROJECT_SLUG}); "
        f"{start_date}..{end_date}"
    )

    for person in approvers:
        login = person["github"]
        key = login.lower()
        n = review_counts.get(key, 0)
        if n > 0:
            continue

        row = {column: "" for column in COLUMNS}
        row["Name"] = person["name"]
        row["GitHub"] = login
        row["Organization"] = person["affiliation"]
        row["Project"] = projects_from_maintainer_roles(person["roles"])
        row["Current Role"] = normalize_maintainer_roles(person["roles"])
        row["Proposed Role"] = ""
        row["Issue Link"] = MAINTAINERS_MD_GITHUB_URL
        row["Meets Rubric"] = "No"
        row["Red Flags"] = (
            f"No Argoproj PR reviews in window ({window_note}; leaderboard count=0)"
        )
        row["Decision"] = ""
        row["Status"] = "Maintainer audit"
        audit_rows.append(row)

    audit_rows.sort(key=lambda r: (r["GitHub"].lower()))
    return audit_rows


def load_dotenv(path: Path) -> None:
    """Set env vars from a simple KEY=value file; does not override existing env."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip("'\"")
        if key:
            os.environ.setdefault(key, value)


def _extract_next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    # Format: <url>; rel="next", <url>; rel="last"
    for part in link_header.split(","):
        section = part.strip()
        if 'rel="next"' in section:
            match = re.search(r"<([^>]+)>", section)
            if match:
                return match.group(1)
    return None


def fetch_issues_for_label(label: str, state: str, token: str | None) -> Iterable[Dict]:
    params = {
        "state": state,
        "labels": label,
        "per_page": "100",
        "page": "1",
    }
    url = f"{BASE_API_URL}?{urllib.parse.urlencode(params)}"

    while url:
        req = urllib.request.Request(url)
        req.add_header("Accept", "application/vnd.github+json")
        req.add_header("X-GitHub-Api-Version", "2022-11-28")
        if token:
            req.add_header("Authorization", f"Bearer {token}")

        try:
            with urlopen_request(req, timeout=120) as resp:
                charset = resp.get_content_charset()
                payload = resp.read().decode(charset)
                items = json.loads(payload)
                for issue in items:
                    # Exclude pull requests from /issues endpoint.
                    if "pull_request" not in issue:
                        yield issue
                url = _extract_next_link(resp.headers.get("Link"))
        except urllib.error.HTTPError as err:
            if err.code == 401 and token:
                token = None
                req = urllib.request.Request(url)
                req.add_header("Accept", "application/vnd.github+json")
                req.add_header("X-GitHub-Api-Version", "2022-11-28")
                continue
            details = err.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"GitHub API request failed ({err.code} {err.reason}) for {url}\n{details}"
            ) from err


def parse_username_from_title(title: str, fallback: str) -> str:
    # Handles:
    # "REQUEST: New membership for @username"
    # "REQUEST: Promotion to Reviewer for username"
    # "WIP REQUEST: Promotion to Scoped Approver (docs) for username"
    match = re.search(r"\bfor\s+@?([A-Za-z0-9][A-Za-z0-9-]*)\b", title, flags=re.IGNORECASE)
    if match:
        return match.group(1)
    return fallback


def parse_proposed_role(title: str, labels: List[str]) -> str:
    lower_title = title.lower()
    if "membership" in lower_title or "type/membership-request" in labels:
        return "Member"

    match = re.search(r"promotion\s+to\s+(.+?)\s+for\b", title, flags=re.IGNORECASE)
    if match:
        return match.group(1).strip()

    if "type/promotion-request" in labels:
        return "Promotion"
    return ""


def parse_current_role(title: str, labels: List[str]) -> str:
    """
    Infer the role *before* the requested change using the promotion ladder in
    https://github.com/argoproj/argoproj/blob/main/community/membership.md
    (Reviewer expects Member; Approver expects Reviewer). Not read from the doc
    file — membership.md defines roles, not who holds them.

    Membership requests leave this blank (not yet an org member). Non-standard
    titles may not match and stay blank.
    """
    lower_title = title.lower()
    if "membership" in lower_title or "type/membership-request" in labels:
        return ""

    if "promotion" not in lower_title and "type/promotion-request" not in labels:
        return ""

    # Approver (including scoped approver): prior role is Reviewer.
    if re.search(r"promotion\s+to\s+.*\bapprover\b", lower_title):
        return "Reviewer"

    # Reviewer (including scoped reviewer): prior role is Member.
    if re.search(r"promotion\s+to\s+.*\breviewer\b", lower_title):
        return "Member"

    return ""


def _slice_after_heading_line(body: str, heading_text: str) -> str:
    """Return markdown body under `### <heading_text>` until the next `###` or EOF."""
    if not body:
        return ""
    escaped = re.escape(heading_text)
    pattern = rf"(?ms)^###\s+{escaped}\s*\r?\n(.*?)(?=^\s*###\s|\Z)"
    match = re.search(pattern, body)
    return match.group(1).strip() if match else ""


def _extract_mentions(text: str, exclude: Set[str]) -> List[str]:
    """Ordered unique @handles (case-insensitive)."""
    exclude_l = {x.lower() for x in exclude if x}
    seen: Set[str] = set()
    out: List[str] = []
    for match in MENTION_RE.finditer(text):
        handle = match.group(1)
        if "<" in handle or ">" in handle:
            continue
        hl = handle.lower()
        if hl in exclude_l or hl in seen:
            continue
        seen.add(hl)
        out.append(handle)
    return out


def _parse_applicant_login(body: Optional[str]) -> Optional[str]:
    if not body:
        return None
    section = _slice_after_heading_line(body, "GitHub Username")
    if not section:
        return None
    match = MENTION_RE.search(section)
    return match.group(1) if match else None


def parse_sponsors(body: Optional[str], applicant_fallback: str) -> Tuple[str, str]:
    """
    Parse ### Lead Sponsor(s) / ### Other Sponsors (promotion) or ### Sponsors (membership).

    Membership: first sponsor → Sponsored By Lead, remaining → Sponsored By Other (matches common sheets).
    """
    applicant = _parse_applicant_login(body) or applicant_fallback
    exclude: Set[str] = {applicant}

    if not body or not body.strip():
        return "", ""

    lead_section = _slice_after_heading_line(body, "Lead Sponsor(s)")
    if not lead_section:
        lead_section = _slice_after_heading_line(body, "Lead Sponsors")

    other_section = _slice_after_heading_line(body, "Other Sponsors")
    membership_section = _slice_after_heading_line(body, "Sponsors")

    lead_handles: List[str] = []
    other_handles: List[str] = []

    if lead_section or other_section:
        lead_handles = _extract_mentions(lead_section, exclude)
        other_handles = _extract_mentions(other_section, exclude)
    elif membership_section:
        mentions = _extract_mentions(membership_section, exclude)
        if mentions:
            lead_handles = [mentions[0]]
            other_handles = mentions[1:]

    lead_str = ", ".join(lead_handles)
    other_str = ", ".join(other_handles)
    return lead_str, other_str


def parse_projects(body: Optional[str]) -> str:
    """
    Fill Project from ### Sub-project(s) checklist (promotion template), else
    detect Argo CD / Events / Rollouts / Workflows mentions in the body.
    """
    if not body or not body.strip():
        return ""

    picked: List[str] = []
    seen_lower: Set[str] = set()

    for heading in ("Sub-project(s)", "Sub-projects", "Subproject(s)"):
        section = _slice_after_heading_line(body, heading)
        if not section:
            continue
        for line in section.splitlines():
            match = CHECKBOX_SUBPROJECT_LINE.match(line.strip())
            if not match:
                continue
            name = match.group(2).strip().rstrip(".,;")
            if not name:
                continue
            key = name.lower()
            if key in seen_lower:
                continue
            seen_lower.add(key)
            picked.append(name)
        if picked:
            return ", ".join(picked)

    for canon in KNOWN_SUBPROJECTS:
        if re.search(rf"\b{re.escape(canon)}\b", body, flags=re.IGNORECASE):
            picked.append(canon)

    return ", ".join(picked)


def fetch_github_profile_company(login: str, token: Optional[str]) -> str:
    """
    Return the user's public profile \"company\" (employer / affiliation).

    This is the GitHub profile field, not membership in a GitHub organization.
    Cached per login for the duration of the script run.
    """
    if not login:
        return ""
    if login in _github_user_company_cache:
        return _github_user_company_cache[login]

    url = f"https://api.github.com/users/{urllib.parse.quote(login)}"
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if token:
        req.add_header("Authorization", f"Bearer {token}")

    try:
        with urlopen_request(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode(resp.get_content_charset()))
    except (urllib.error.HTTPError, RuntimeError) as err:
        _github_user_company_cache[login] = ""
        if isinstance(err, urllib.error.HTTPError):
            if err.code != 404:
                details = err.read().decode("utf-8", errors="replace")
                print(
                    f"warning: could not fetch profile for @{login}: HTTP {err.code}\n{details}",
                    file=sys.stderr,
                )
        elif "404" not in str(err):
            print(f"warning: could not fetch profile for @{login}: {err}", file=sys.stderr)
        return ""
    except OSError as err:
        _github_user_company_cache[login] = ""
        print(f"warning: could not fetch profile for @{login}: {err}", file=sys.stderr)
        return ""

    raw = payload.get("company")
    company = (raw or "").strip() if isinstance(raw, str) else ""
    if company.startswith("@"):
        company = company[1:].strip()
    _github_user_company_cache[login] = company
    return company


def build_row(
    issue: Dict,
    token: Optional[str],
    maintainers: Optional[Dict[str, Dict[str, str]]] = None,
) -> Dict[str, str]:
    title = issue.get("title", "").strip()
    issue_labels = [x.get("name", "") for x in issue.get("labels", []) if x.get("name")]
    api_user = issue.get("user", {}) or {}
    github_login = api_user.get("login", "")
    parsed_login = parse_username_from_title(title, github_login)

    row = {column: "" for column in COLUMNS}
    row["Name"] = parsed_login
    row["GitHub"] = parsed_login
    row["Organization"] = fetch_github_profile_company(parsed_login, token)
    maintainer = (maintainers or {}).get(parsed_login.lower())
    if maintainer:
        row["Current Role"] = normalize_maintainer_roles(maintainer["roles"])
    else:
        row["Current Role"] = parse_current_role(title, issue_labels)
    row["Proposed Role"] = parse_proposed_role(title, issue_labels)
    row["Issue Link"] = issue.get("html_url", "")
    body = issue.get("body")
    if isinstance(body, str):
        row["Project"] = parse_projects(body)
        lead_sp, other_sp = parse_sponsors(body, parsed_login)
        row["Sponsored By Lead"] = lead_sp
        row["Sponsored By Other"] = other_sp
    row["Status"] = issue.get("state", "").capitalize()
    return row


def write_tsv(rows: List[Dict[str, str]], output_path: str) -> None:
    with open(output_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fetch argoproj membership and promotion request issues and export "
            "them as a tab-delimited CSV matching the local sample layout."
        )
    )
    parser.add_argument(
        "--output",
        default="argoproj-membership-requests.tsv",
        help="Output file path (tab-delimited text). Default: %(default)s",
    )
    parser.add_argument(
        "--state",
        choices=("open", "closed", "all"),
        default="open",
        help="Issue state to include. Default: %(default)s",
    )
    parser.add_argument(
        "--token",
        default=os.environ.get("GITHUB_TOKEN", ""),
        help=(
            "GitHub token, or set GITHUB_TOKEN in the environment or in a gitignored "
            ".env file next to this script."
        ),
    )
    default_start, default_end = default_lfx_date_range_iso()
    parser.add_argument(
        "--audit-inactive-approvers",
        action="store_true",
        help=(
            "Append rows for MAINTAINERS.md Approvers with zero pull_request-reviewed "
            "counts from LFX Insights (see --lfx-*)."
        ),
    )
    parser.add_argument(
        "--lfx-start-date",
        default=default_start,
        metavar="YYYY-MM-DD",
        help=f"LFX window start (inclusive). Default: rolling 365d ({default_start})",
    )
    parser.add_argument(
        "--lfx-end-date",
        default=default_end,
        metavar="YYYY-MM-DD",
        help=f"LFX window end (inclusive). Default: today UTC ({default_end})",
    )
    return parser.parse_args()


def main() -> int:
    repo_root = Path(__file__).resolve().parent
    load_dotenv(repo_root / ".env")
    args = parse_args()
    token = args.token or None

    maintainers_md = http_get_text(MAINTAINERS_MD_URL)
    maintainers = maintainers_by_github(maintainers_md)

    seen_issue_numbers = set()
    rows: List[Dict[str, str]] = []
    for label in LABELS:
        for issue in fetch_issues_for_label(label=label, state=args.state, token=token):
            number = issue.get("number")
            if number in seen_issue_numbers:
                continue
            seen_issue_numbers.add(number)
            rows.append(build_row(issue, token, maintainers))

    # Keep ordering predictable for reviews/spreadsheets.
    rows.sort(key=lambda row: row["Issue Link"], reverse=True)

    audit_count = 0
    if args.audit_inactive_approvers:
        audit_rows = build_inactive_approver_audit_rows(
            start_date=args.lfx_start_date,
            end_date=args.lfx_end_date,
            md_text=maintainers_md,
        )
        audit_count = len(audit_rows)
        rows.extend(audit_rows)

    write_tsv(rows, args.output)

    print(f"Wrote {len(rows)} rows to {args.output} ({len(rows) - audit_count} issues)")
    if audit_count:
        print(f"  + {audit_count} maintainer audit row(s) (0 LFX PR reviews in window)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
