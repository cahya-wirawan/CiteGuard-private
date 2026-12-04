"""Checks a running API in `AUTH_MODE=prod` from the outside (W4-06):
`python -m app.auth.prod_check [--base-url URL] [--redirect-uri URI]`.

It makes only requests a browser could make, and none to Google:

- `/auth/config` names the Google login;
- the dev routes (`/auth/dev/login`, `/auth/dev/register`) answer 404;
- `/auth/me` without a session answers 401;
- with `ENVIRONMENT=production`, the interactive docs answer 404;
- `/auth/google/login` redirects to Google's authorization endpoint with the
  authorization code flow, PKCE (`S256`), a state and a nonce, the client ID
  and the redirect URI (compared with `--redirect-uri` when given), and sets
  the OAuth cookie scoped to the Google routes, `HttpOnly`, `SameSite=lax`,
  and `Secure` when the API is served over HTTPS.

That the secrets are enforced is checked at start-up (`Settings`): an API in
prod mode without the Google settings or with a short JWT secret does not
start. What this cannot check is the login itself: a person signs in with a
real Google account and creates a project (README, "Verifying production login").
"""

import argparse
import sys
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any, Final
from urllib.parse import parse_qs, urlsplit

import httpx

from app.auth.google import OAUTH_COOKIE, OAUTH_COOKIE_PATH

API: Final = "/api/v1"
GOOGLE_AUTHORIZE_HOST: Final = "accounts.google.com"


# An `httpx.Client` with the API's origin as base URL; tests pass Starlette's
# TestClient, which has the same interface but is built on its own httpx fork.
HttpClient = Any


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str = ""


def _status(client: HttpClient, method: str, path: str, expected: int, name: str) -> Check:
    try:
        response = client.request(method, path, json={} if method == "POST" else None)
    except httpx.HTTPError as error:
        return Check(name, False, f"{type(error).__name__}: {error}")
    return Check(name, response.status_code == expected, f"HTTP {response.status_code}")


def _config(client: HttpClient) -> Check:
    name = "/auth/config names the Google login"
    try:
        body = client.get(f"{API}/auth/config").json()
    except (httpx.HTTPError, ValueError) as error:
        return Check(name, False, f"{type(error).__name__}: {error}")
    ok = body.get("auth_mode") == "prod" and body.get("login_url") == f"{API}/auth/google/login"
    return Check(name, ok, f"auth_mode={body.get('auth_mode')!r}")


def _oauth_cookie(response: Any, https: bool) -> Check:
    name = COOKIE_CHECK
    headers = [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie"]
    for header in headers:
        cookie = SimpleCookie()
        cookie.load(header)
        if OAUTH_COOKIE not in cookie:
            continue
        morsel = cookie[OAUTH_COOKIE]
        problems = []
        if morsel["path"] != OAUTH_COOKIE_PATH:
            problems.append(f"path {morsel['path']!r}")
        if not morsel["httponly"]:
            problems.append("not HttpOnly")
        if str(morsel["samesite"]).lower() != "lax":
            problems.append(f"SameSite {morsel['samesite']!r}")
        if https and not morsel["secure"]:
            problems.append("not Secure over HTTPS")
        return Check(name, not problems, ", ".join(problems) or "ok")
    return Check(name, False, "not set")


COOKIE_CHECK: Final = f"the {OAUTH_COOKIE} cookie is scoped and protected"


def _google_login(client: HttpClient, redirect_uri: str | None, https: bool) -> list[Check]:
    name = "/auth/google/login redirects to Google with PKCE"
    try:
        response = client.get(f"{API}/auth/google/login", follow_redirects=False)
    except httpx.HTTPError as error:
        failed = f"{type(error).__name__}: {error}"
        return [Check(name, False, failed), Check(COOKIE_CHECK, False, "no response")]
    location = response.headers.get("location", "")
    if not response.is_redirect or not location:
        return [
            Check(name, False, f"HTTP {response.status_code}, no redirect"),
            _oauth_cookie(response, https),
        ]
    url = urlsplit(location)
    query = {key: values[0] for key, values in parse_qs(url.query).items()}
    problems = []
    if url.scheme != "https" or url.hostname != GOOGLE_AUTHORIZE_HOST:
        problems.append(f"goes to {url.scheme}://{url.hostname}")
    if query.get("response_type") != "code":
        problems.append(f"response_type {query.get('response_type')!r}")
    if query.get("code_challenge_method") != "S256" or not query.get("code_challenge"):
        problems.append("no S256 code challenge")
    if not query.get("state") or not query.get("nonce"):
        problems.append("no state or nonce")
    if not query.get("client_id"):
        problems.append("no client_id")
    scopes = set(query.get("scope", "").split())
    if not {"openid", "email"} <= scopes:
        problems.append(f"scope {query.get('scope')!r}")
    sent = query.get("redirect_uri")
    if redirect_uri is not None and sent != redirect_uri:
        problems.append(f"redirect_uri {sent!r}, expected {redirect_uri!r}")
    detail = ", ".join(problems) or f"redirect_uri {sent}"
    return [Check(name, not problems, detail), _oauth_cookie(response, https)]


def run_checks(
    client: HttpClient, *, redirect_uri: str | None = None, production: bool = True
) -> list[Check]:
    """`client` has the API's origin as its base URL."""
    https = client.base_url.scheme == "https"
    checks = [
        _config(client),
        _status(client, "POST", f"{API}/auth/dev/login", 404, "/auth/dev/login is absent"),
        _status(client, "POST", f"{API}/auth/dev/register", 404, "/auth/dev/register is absent"),
        _status(client, "GET", f"{API}/auth/me", 401, "/auth/me needs a session"),
    ]
    if production:
        checks.append(_status(client, "GET", f"{API}/docs", 404, "the API docs are off"))
    return checks + _google_login(client, redirect_uri, https)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.auth.prod_check", description=__doc__)
    parser.add_argument(
        "--base-url",
        default="http://localhost:5173",
        help="the origin the browser uses (default: the frontend in Compose, which forwards /api)",
    )
    parser.add_argument("--redirect-uri", help="the GOOGLE_REDIRECT_URI the API should send")
    parser.add_argument(
        "--development",
        action="store_true",
        help="ENVIRONMENT=development: do not expect the API docs to be off",
    )
    args = parser.parse_args(argv)
    with httpx.Client(base_url=args.base_url, timeout=10.0) as client:
        checks = run_checks(client, redirect_uri=args.redirect_uri, production=not args.development)
    for check in checks:
        print(f"[{'x' if check.ok else ' '}] {check.name}: {check.detail}")
    failed = [check for check in checks if not check.ok]
    print(f"{len(checks) - len(failed)} of {len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
