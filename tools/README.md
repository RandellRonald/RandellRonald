# GitHub Portfolio Audit

A small Python command-line tool for reviewing public portfolio repositories. It reads the official GitHub REST API and highlights metadata gaps, so you can decide which real projects need better descriptions, topics, READMEs or licensing information.

## Run

From the repository root with Python 3.9 or newer (no packages required):

```bash
python3 tools/portfolio_audit.py
python3 tools/portfolio_audit.py RandellRonald --format json
python3 tools/portfolio_audit.py RandellRonald --metadata-only
```

The default account is `RandellRonald`; supply another GitHub login to audit its public repositories. The table reports language, description presence, topic count, README status, SPDX license metadata, stars, forks and archive status. JSON includes the actual description and topic list for scripting. Active original repositories with the most gaps appear first; forks and archived repositories remain included but are separated from the active original projects in the summary.

A metadata gap is a review prompt, not proof that a repository is low quality, unlicensed or in need of an edit. A README lookup with HTTP 404 is reported as "not found"; metadata-only mode reports "not checked". Exit code 0 means the audit completed, even if it found gaps. Exit code 1 means an API/network error prevented completion; incomplete output is not reported as an audit.

## Requests and credentials

- The utility sends only read-only HTTPS GET requests to `api.github.com`, with a per-request timeout (default 10 seconds).
- Public audit data normally needs no authentication. Requests are paginated, and the full audit requires an extra README lookup per repository. `--metadata-only` avoids those extra lookups.
- If you encounter a rate limit, wait for it to reset. You may securely set an optional, authorized read-only `GITHUB_TOKEN` environment variable locally. Do not put a token on the command line, in source, or in logs. The tool will not print the credential, follow redirects or inspect private repositories.
- With a GitHub token, its existing permissions and rate limits still apply. The utility does not create, modify, star, fork or delete repositories.

See [List repositories for a user](https://docs.github.com/en/rest/repos/repos#list-repositories-for-a-user), [Get a repository README](https://docs.github.com/en/rest/repos/contents#get-a-repository-readme) and [REST API rate limits](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api).

## Tests

```bash
python3 -m unittest discover -s tools/tests -v
```

The isolated tests use controlled responses (no token or internet required) to verify request scope, pagination, authentication handling, rate limiting, README status, ranking, JSON output and error exit codes.

Optional live smoke test:

```bash
python3 tools/portfolio_audit.py RandellRonald --metadata-only
```
