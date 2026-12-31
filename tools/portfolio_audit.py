#!/usr/bin/env python3
"""Audit the public repository metadata of a GitHub account."""

import argparse
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_BASE = "https://api.github.com"
API_VERSION = "2026-03-10"
PAGE_SIZE = 100


class AuditError(Exception):
    """A read-only audit could not be completed."""


class NoRedirect(HTTPRedirectHandler):
    """Never forward an optional authorization header to a redirected URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHubClient:
    def __init__(self, token=None, timeout=10.0, opener=None):
        if timeout <= 0:
            raise ValueError("Timeout must be positive.")
        self.timeout = timeout
        self.opener = opener if opener is not None else build_opener(NoRedirect())
        self.headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": API_VERSION,
            "User-Agent": "github-portfolio-audit",
        }
        if token:
            if any(ch.isspace() for ch in token):
                raise AuditError("GITHUB_TOKEN contains whitespace.")
            self.headers["Authorization"] = "Bearer " + token

    def get(self, path, *, allow_missing=False):
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("Only relative GitHub API paths are permitted.")
        request = Request(API_BASE + path, headers=self.headers, method="GET")
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                return json.load(response)
        except HTTPError as error:
            status = error.code
            headers = error.headers or {}
            error.close()
            if status == 404 and allow_missing:
                return None
            if status == 429 or (status == 403 and (
                headers.get("X-RateLimit-Remaining") == "0"
                or headers.get("Retry-After") is not None
            )):
                # Do not retry or reveal arbitrary response body/header values.
                raise AuditError(
                    "GitHub API rate limit reached. Wait for the limit to reset "
                    "or use an authorized read-only token; --metadata-only needs fewer requests."
                ) from None
            if status == 403:
                raise AuditError(
                    "GitHub denied the request (HTTP 403). Check permissions or wait "
                    "if a secondary rate limit applies."
                ) from None
            if 300 <= status < 400:
                raise AuditError("GitHub redirected the request. Retry the current account/repository name.") from None
            if status == 401:
                raise AuditError("GitHub rejected the supplied credential (HTTP 401).") from None
            raise AuditError(f"GitHub API returned HTTP {status}.") from None
        except (URLError, OSError, TimeoutError):
            raise AuditError("Unable to reach the GitHub API before the request deadline.") from None
        except (ValueError, UnicodeError):
            raise AuditError("GitHub returned an invalid JSON response.") from None

    def owned_repositories(self, username):
        owner = quote(username, safe="")
        page = 1
        seen = set()
        while True:
            params = urlencode({
                "type": "owner", "sort": "full_name", "direction": "asc",
                "per_page": PAGE_SIZE, "page": page,
            })
            rows = self.get(f"/users/{owner}/repos?{params}")
            if not isinstance(rows, list):
                raise AuditError("GitHub returned an unexpected repository list.")
            page_ids = set()
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("id"), int):
                    raise AuditError("GitHub returned a repository with missing metadata.")
                repo_id = row["id"]
                if repo_id in seen or repo_id in page_ids:
                    continue
                page_ids.add(repo_id)
                actual_owner = (row.get("owner") or {}).get("login", "")
                if row.get("private") is not False or actual_owner.casefold() != username.casefold():
                    continue
                yield row
            if len(rows) < PAGE_SIZE:
                return
            if not page_ids:
                raise AuditError("GitHub repeated a full repository page; audit stopped.")
            seen.update(page_ids)
            page += 1

    def readme_status(self, owner, name):
        path = f"/repos/{quote(owner, safe='')}/{quote(name, safe='')}/readme"
        response = self.get(path, allow_missing=True)
        if response is None:
            return "not found"
        if not isinstance(response, dict) or not response.get("path"):
            raise AuditError("GitHub returned an unexpected README response.")
        return "present"


def audit(client, username, *, metadata_only=False):
    result = []
    for repo in client.owned_repositories(username):
        owner = repo["owner"]["login"]
        name = repo["name"]
        description = repo.get("description") or ""
        topics = repo.get("topics") or []
        license_id = (repo.get("license") or {}).get("spdx_id")
        readme = "not checked" if metadata_only else client.readme_status(owner, name)
        gaps = []
        if not description.strip():
            gaps.append("description")
        if not topics:
            gaps.append("topics")
        if readme == "not found":
            gaps.append("README")
        if not license_id or license_id == "NOASSERTION":
            gaps.append("license metadata")
        result.append({
            "repository": f"{owner}/{name}",
            "url": f"https://github.com/{owner}/{name}",
            "language": repo.get("language"),
            "description": description,
            "topics": topics,
            "readme": readme,
            "license": license_id,
            "stars": repo.get("stargazers_count", 0),
            "fork": bool(repo.get("fork")),
            "archived": bool(repo.get("archived")),
            "updated_at": repo.get("updated_at"),
            "metadata_gaps": gaps,
        })
    # Lead with actionable gaps in non-archived original repositories.
    result.sort(key=lambda row: (
        row["archived"] or row["fork"],
        -len(row["metadata_gaps"]),
        row["repository"].casefold(),
    ))
    return result


def table(rows):
    headers = ("Repository", "Language", "Desc", "Topics", "README", "License", "Stars", "Status", "Metadata gaps")
    cells = []
    for row in rows:
        status = ", ".join(key for key in ("fork", "archived") if row[key]) or "active"
        cells.append((
            row["repository"], row["language"] or "-",
            "yes" if row["description"].strip() else "no",
            str(len(row["topics"])), row["readme"], row["license"] or "-",
            str(row["stars"]), status, ", ".join(row["metadata_gaps"]) or "-",
        ))
    widths = [max(len(field) for field in column) for column in zip(headers, *cells)]
    def format_row(fields):
        return "  ".join(value.ljust(width) for value, width in zip(fields, widths)).rstrip()
    totals = sum(bool(row["metadata_gaps"]) for row in rows if not row["archived"] and not row["fork"])
    lines = [format_row(headers), format_row(tuple("-" * count for count in widths))]
    lines.extend(format_row(fields) for fields in cells)
    lines.append(f"\n{len(rows)} owned public repositories; {totals} active original repositories have metadata gaps.")
    lines.append("Metadata indicators are not a code-quality judgment or proof of licensing.")
    return "\n".join(lines)


def positive_timeout(text):
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError("use a positive number") from None
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("use a finite positive number")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username", nargs="?", default="RandellRonald", help="GitHub account login")
    parser.add_argument("--format", choices=("table", "json"), default="table")
    parser.add_argument("--metadata-only", action="store_true", help="skip per-repository README checks")
    parser.add_argument("--timeout", type=positive_timeout, default=10.0, help="seconds per request (default: 10)")
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})", args.username):
        parser.error("username must be a GitHub account login (letters, numbers, hyphens)")
    try:
        client = GitHubClient(token=os.environ.get("GITHUB_TOKEN"), timeout=args.timeout)
        rows = audit(client, args.username, metadata_only=args.metadata_only)
    except AuditError as error:
        print(f"Audit incomplete: {error}", file=sys.stderr)
        return 1
    if args.format == "json":
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        print(table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
