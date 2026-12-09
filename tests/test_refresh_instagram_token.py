"""The token refresh script never displays, logs or passes a token on argv."""

import subprocess
from types import SimpleNamespace

import pytest

from scripts import refresh_instagram_token as refresh

APP_SECRET = "FAKE_APP_SECRET_FOR_TESTS"
SHORT = "EAA" + "S" * 24
LONG_USER = "EAA" + "L" * 24
PAGE = "EAA" + "P" * 24
SECRETS = (APP_SECRET, SHORT, LONG_USER, PAGE)
ACCOUNT = "17840000000000001"
GOOD_SCOPES = sorted(refresh.REQUIRED_SCOPES | {"business_management"})


def response(payload, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload)


class FakeGraph:
    def __init__(self, scopes=GOOD_SCOPES, pages=None):
        self.scopes = scopes
        self.pages = pages
        self.calls = []

    def post(self, url, *, data, timeout):
        self.calls.append(("POST", url, data))
        assert url.endswith("/oauth/access_token")
        assert data["fb_exchange_token"] == SHORT and data["client_secret"] == APP_SECRET
        return response({"access_token": LONG_USER, "token_type": "bearer"})

    def get(self, url, *, params, timeout):
        self.calls.append(("GET", url, params))
        if url.endswith("/me/accounts"):
            assert params["access_token"] == LONG_USER
            pages = self.pages if self.pages is not None else [
                {"id": "1", "name": "Other", "access_token": "EAA" + "O" * 24},
                {"id": "2", "name": "Artfolio", "access_token": PAGE,
                 "instagram_business_account": {"id": ACCOUNT}},
            ]
            return response({"data": pages})
        if url.endswith("/debug_token"):
            return response({"data": {
                "is_valid": True, "type": "PAGE", "expires_at": 0,
                "data_access_expires_at": 1796000000, "scopes": self.scopes,
            }})
        raise AssertionError(url)


class FakeRunner:
    def __init__(self, returncode=0):
        self.calls = []
        self.returncode = returncode

    def __call__(self, argv, *, input, text, stdout, stderr, check):
        self.calls.append((list(argv), input))
        return subprocess.CompletedProcess(argv, self.returncode, "", "")


class Keychain:
    def __init__(self):
        self.values = {"INSTAGRAM_ACCOUNT_ID": ACCOUNT}

    def read(self, variable, *, profile):
        return self.values.get(variable)


def run(graph, runner, keychain, answers, *, skip_github=False):
    printed = []
    hidden = iter([APP_SECRET, SHORT])
    visible = iter(answers)

    def fake_runner(argv, **kwargs):
        result = runner(argv, **kwargs)
        if argv[0] == "/usr/bin/security":
            keychain.values["INSTAGRAM_ACCESS_TOKEN"] = PAGE
        return result

    code = refresh.run(
        repository="owner/repo", skip_github=skip_github,
        http_get=graph.get, http_post=graph.post,
        ask_hidden=lambda prompt: next(hidden), ask=lambda prompt: next(visible),
        out=printed.append, keychain_reader=keychain.read, runner=fake_runner,
    )
    return code, "\n".join(printed)


def assert_no_secret(text):
    for secret in SECRETS:
        assert secret not in text


def test_full_refresh_writes_through_stdin_and_never_prints_tokens(capsys):
    graph, runner, keychain = FakeGraph(), FakeRunner(), Keychain()
    code, printed = run(graph, runner, keychain, ["123", "yes"])
    captured = capsys.readouterr()
    assert code == 0
    assert_no_secret(printed + captured.out + captured.err)
    assert "data_access_expires_at" in printed and "PAGE" in printed
    security, *github = runner.calls
    assert security[0] == ["/usr/bin/security", "-i"] and PAGE in security[1]
    assert "com.artfolio.instagram-insights.INSTAGRAM_ACCESS_TOKEN" in security[1]
    assert [argv[3] for argv, _ in github] == list(refresh.GITHUB_SECRETS)
    assert all(stdin == PAGE for _, stdin in github)
    for argv, _ in runner.calls:
        assert_no_secret(" ".join(argv))
    # Long-lived exchange sends secrets in the POST body, not the URL.
    method, url, _ = graph.calls[0]
    assert method == "POST"
    assert_no_secret(url)


def test_cancel_writes_nothing():
    runner = FakeRunner()
    code, printed = run(FakeGraph(), runner, Keychain(), ["123", "no"])
    assert code == 1 and runner.calls == []
    assert "Nothing was written" in printed


def test_missing_permission_aborts_before_any_write():
    runner = FakeRunner()
    graph = FakeGraph(scopes=["instagram_basic", "pages_show_list"])
    with pytest.raises(refresh.RefreshError, match="instagram_content_publish"):
        run(graph, runner, Keychain(), ["123", "yes"])
    assert runner.calls == []


def test_unlinked_instagram_account_aborts():
    graph = FakeGraph(pages=[{"id": "1", "name": "Other", "access_token": PAGE}])
    with pytest.raises(refresh.RefreshError, match="found 0"):
        run(graph, FakeRunner(), Keychain(), ["123", "yes"])


def test_skip_github_updates_keychain_only():
    runner = FakeRunner()
    code, _ = run(FakeGraph(), runner, Keychain(), ["123", "yes"], skip_github=True)
    assert code == 0 and [argv[0] for argv, _ in runner.calls] == ["/usr/bin/security"]


def test_graph_error_message_is_redacted():
    def failing_post(url, *, data, timeout):
        return response({"error": {"code": 190, "message": f"bad token {SHORT}"}}, status=400)

    with pytest.raises(refresh.RefreshError) as error:
        refresh.exchange_long_lived_user_token(
            lambda url, **kw: failing_post(url, **kw), "123", APP_SECRET, SHORT)
    assert "code=190" in str(error.value)
    assert_no_secret(str(error.value))


def test_failed_github_write_is_redacted():
    runner = FakeRunner(returncode=1)
    with pytest.raises(refresh.RefreshError, match="exit 1") as error:
        refresh.write_github_secret("X", PAGE, repository="owner/repo", runner=runner)
    assert_no_secret(str(error.value))


def test_non_interactive_stdin_is_refused(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", SimpleNamespace(isatty=lambda: False))
    assert refresh.main([]) == 2
