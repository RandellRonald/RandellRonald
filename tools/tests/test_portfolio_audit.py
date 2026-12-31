import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from tools import portfolio_audit as audit


def repository(repo_id, **changes):
    data = {
        "id": repo_id, "name": f"repo-{repo_id}", "owner": {"login": "Example"},
        "private": False, "description": "Small service", "topics": ["cloud"],
        "language": "Python", "license": {"spdx_id": "MIT"}, "fork": False,
        "archived": False, "stargazers_count": 2, "updated_at": "2026-01-01T00:00:00Z",
    }
    data.update(changes)
    return data


class FakeOpener:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error
        self.requests = []

    def open(self, request, timeout):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return io.BytesIO(json.dumps(self.result).encode())


def http_error(code, headers=None):
    message = Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return HTTPError("https://api.github.com/repos/Example/repo", code, "error", message, io.BytesIO())


class ClientTests(unittest.TestCase):
    def test_get_uses_https_get_version_and_timeout(self):
        opener = FakeOpener(result={"path": "README.md"})
        client = audit.GitHubClient(token="test-token", timeout=3.5, opener=opener)
        self.assertEqual(client.readme_status("Example", "project"), "present")
        req, timeout = opener.requests[0]
        self.assertEqual(req.full_url, "https://api.github.com/repos/Example/project/readme")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"), "Bearer test-token")
        self.assertEqual(req.get_header("X-github-api-version"), audit.API_VERSION)
        self.assertEqual(timeout, 3.5)

    def test_token_is_optional_and_unsafe_paths_refused(self):
        opener = FakeOpener(result=[])
        client = audit.GitHubClient(opener=opener)
        client.get("/users/Example/repos")
        self.assertIsNone(opener.requests[0][0].get_header("Authorization"))
        for path in ("https://elsewhere.invalid", "//elsewhere.invalid"):
            with self.assertRaises(ValueError):
                client.get(path)

    def test_redirects_are_not_followed(self):
        self.assertIsNone(audit.NoRedirect().redirect_request(None, None, 302, "", {}, "https://other.invalid"))
        client = audit.GitHubClient(opener=FakeOpener(error=http_error(302)))
        with self.assertRaisesRegex(audit.AuditError, "redirected"):
            client.get("/repos/Example/project/readme")

    def test_readme_404_is_not_confused_with_access_failure(self):
        absent_client = audit.GitHubClient(opener=FakeOpener(error=http_error(404)))
        self.assertEqual(absent_client.readme_status("Example", "repo"), "not found")
        with self.assertRaisesRegex(audit.AuditError, "HTTP 404"):
            absent_client.get("/users/Example/repos")
        forbidden_client = audit.GitHubClient(opener=FakeOpener(error=http_error(403)))
        with self.assertRaisesRegex(audit.AuditError, "HTTP 403"):
            forbidden_client.readme_status("Example", "repo")

    def test_primary_secondary_rate_limit_and_network_error(self):
        for code, headers in (
            (403, {"X-RateLimit-Remaining": "0"}),
            (403, {"Retry-After": "30"}),
            (429, {}),
        ):
            client = audit.GitHubClient(opener=FakeOpener(error=http_error(code, headers)))
            with self.assertRaisesRegex(audit.AuditError, "rate limit reached"):
                client.get("/users/Example/repos")
        client = audit.GitHubClient(opener=FakeOpener(error=URLError("private-url-or-credential")))
        with self.assertRaisesRegex(audit.AuditError, "Unable to reach") as caught:
            client.get("/users/Example/repos")
        self.assertNotIn("private-url-or-credential", str(caught.exception))

    def test_pagination_and_ownership_filtering(self):
        client = audit.GitHubClient(opener=FakeOpener())
        first = [repository(i) for i in range(100)]
        second = [
            repository(99), repository(100),
            repository(101, private=True),
            repository(102, owner={"login": "Other"}),
        ]
        with patch.object(client, "get", side_effect=[first, second]) as call:
            repos = list(client.owned_repositories("example"))
        self.assertEqual(len(repos), 101)
        first_params, second_params = [parse_qs(urlsplit(c.args[0]).query) for c in call.call_args_list]
        self.assertEqual(first_params["type"], ["owner"])
        self.assertEqual(first_params["per_page"], ["100"])
        self.assertEqual(second_params["page"], ["2"])

    def test_repeated_page_does_not_loop_forever(self):
        client = audit.GitHubClient(opener=FakeOpener())
        repeated = [repository(i) for i in range(100)]
        with patch.object(client, "get", side_effect=[repeated, repeated]):
            with self.assertRaisesRegex(audit.AuditError, "repeated"):
                list(client.owned_repositories("Example"))


class ReportTests(unittest.TestCase):
    def test_metadata_gap_detection_and_forks_sorted_last(self):
        client = audit.GitHubClient(opener=FakeOpener())
        repos = [
            repository(1, fork=True, topics=[], description=""),
            repository(2),
            repository(3, description=None, topics=[], license={"spdx_id": "NOASSERTION"}),
        ]
        with patch.object(client, "owned_repositories", return_value=repos):
            with patch.object(client, "readme_status", side_effect=["present", "present", "not found"]):
                rows = audit.audit(client, "Example")
        self.assertEqual([r["repository"] for r in rows], ["Example/repo-3", "Example/repo-2", "Example/repo-1"])
        self.assertEqual(rows[0]["metadata_gaps"], ["description", "topics", "README", "license metadata"])
        self.assertIn("3 owned public repositories", audit.table(rows))
        self.assertIn("1 active original repositories have metadata gaps", audit.table(rows))
        self.assertNotIn("README", rows[1]["metadata_gaps"])

    def test_metadata_only_does_not_request_readme(self):
        client = audit.GitHubClient(opener=FakeOpener())
        with patch.object(client, "owned_repositories", return_value=[repository(1)]):
            with patch.object(client, "readme_status") as check:
                rows = audit.audit(client, "Example", metadata_only=True)
        check.assert_not_called()
        self.assertEqual(rows[0]["readme"], "not checked")
        self.assertNotIn("README", rows[0]["metadata_gaps"])

    def test_cli_json_and_incomplete_exit(self):
        fake_client = audit.GitHubClient(opener=FakeOpener())
        with patch.object(audit, "GitHubClient", return_value=fake_client):
            with patch.object(fake_client, "owned_repositories", return_value=[repository(1)]):
                out = io.StringIO()
                with redirect_stdout(out):
                    result = audit.main(["Example", "--metadata-only", "--format", "json"])
                self.assertEqual(result, 0)
                self.assertEqual(json.loads(out.getvalue())[0]["repository"], "Example/repo-1")
            with patch.object(fake_client, "owned_repositories", side_effect=audit.AuditError("rate limit")):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    result = audit.main(["Example"])
                self.assertEqual(result, 1)
                self.assertEqual(out.getvalue(), "")
                self.assertIn("Audit incomplete", err.getvalue())

    def test_empty_table_and_invalid_timeout(self):
        self.assertIn("0 owned public repositories", audit.table([]))
        for bad in ["0", "-1", "inf", "nan", "abc"]:
            with self.assertRaises(audit.argparse.ArgumentTypeError):
                audit.positive_timeout(bad)


if __name__ == "__main__":
    unittest.main()
