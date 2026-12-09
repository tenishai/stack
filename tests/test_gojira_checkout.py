"""The Gojira the page installs is the release the stack file names, fetched
once into a cache; the stranger clones nothing by hand (the stranger run,
2026-11-30: a "Gojira checkout" box nobody could explain)."""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from stack.clients import ToolError
from stack.runs import Runner
from stack.ui import make_app
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl
from tests.test_install_gojira import _app_keys


def _env_with_an_app(tmp_path) -> Path:
    """An env file whose GitHub App is usable, so the page shows the Gojira row
    (what Install Gojira installs) and not the App card in its place."""
    app_id, pem = _app_keys(tmp_path)
    env = tmp_path / "gojira.env"
    env.write_text(f"GOJIRA_PROJECT=proj\nGOJIRA_GITHUB_APP_ID={app_id}\nGOJIRA_GITHUB_APP_PEM={pem}\n")
    return env

STACK = """gojira:
  namespace: gojira
  version: v1.3.1
cluster: {name: sandbox, gcp_project: proj, location: us-central1}
apps: []
"""


def _site(tmp_path, monkeypatch, fetch, stack_text=STACK, latest=None, kubectl=None):
    monkeypatch.setenv("STACK_CACHE", str(tmp_path / "cache"))
    (tmp_path / "stack.yaml").write_text(stack_text)
    k = kubectl or FakeKubectl()
    app = make_app(tmp_path / "p.yaml", Runner(), perform=lambda *a, **k: None, preflight=lambda s, t: [],
                   kubectl=lambda *, env: k, gcloud=lambda *, env: FakeGcloud(), fetch=fetch, github=lambda **kw: FakeGitHub(),
                   latest=latest or (lambda: (_ for _ in ()).throw(AssertionError("the network was asked"))))
    site = TestClient(app)
    site.stack_file = tmp_path / "stack.yaml"
    return site


def _fake_fetch(calls):
    def fetch(version, dest: Path):
        calls.append((version, dest))
        (dest / "scripts").mkdir(parents=True)
        (dest / "scripts" / "install.sh").write_text("#!/bin/bash\nexit 0\n")
        (dest / "docs").mkdir()
        (dest / "docs" / "github-app-setup.md").write_text("| Field | Level |\n|---|---|\n| Zebra permissions | Read & write |\n")
        (dest / "gojira.env.example").write_text("# GOJIRA_PROJECT\nGOJIRA_PROJECT=\n")
    return fetch


def test_adding_a_profile_fetches_the_release_the_stack_file_names_once(tmp_path, monkeypatch):
    calls = []
    site = _site(tmp_path, monkeypatch, _fake_fetch(calls))
    page = site.get("/").text
    assert 'name="gojira_repo"' not in page                        # nothing to type on the add form
    r = site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file)}, follow_redirects=False)
    assert r.status_code == 303
    assert calls == [("v1.3.1", tmp_path / "cache" / "gojira" / "v1.3.1")]
    site.get("/p/sandbox")
    site.get("/p/sandbox/env")
    assert len(calls) == 1                                         # a render never clones
    assert 'name="gojira_repo"' in site.get("/p/sandbox").text    # a developer's override lives in the settings form


# a file that loads (the Gojira row renders only past the parse guard) and
# names no Gojira release
NO_VERSION = """gojira:
  namespace: gojira
cluster: {name: sandbox, gcp_project: proj, location: us-central1}
apps:
  - {name: kobo, repo: tenishai/kobo, deploy_repo: org/infra-kobo-deploy,
     image: r/agent-images/kobo, releases: ghcr.io/tenishai/kobo}
"""


def test_no_version_in_the_stack_file_means_the_newest_release(tmp_path, monkeypatch):
    """The third hand-fiddling item: the stranger file named a Gojira release
    that had to be bumped on every release. Now it names none and the page
    installs the newest; a render names what was fetched and never asks again."""
    calls, asked = [], []
    def latest():
        asked.append(1)
        return "v1.10.0"
    site = _site(tmp_path, monkeypatch, _fake_fetch(calls), stack_text=NO_VERSION, latest=latest)
    env = _env_with_an_app(tmp_path)
    site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)})
    assert asked == [1] and calls == [("v1.10.0", tmp_path / "cache" / "gojira" / "v1.10.0")]
    page = site.get("/p/sandbox").text
    assert "Gojira v1.10.0, the newest release" in page          # what the press installs, said before it
    assert asked == [1] and len(calls) == 1                     # a render asks nothing and clones nothing
    # a profile with no App yet shows the App card, whose walkthrough link is the
    # doc at that release (the fetched one is on this machine already: no clone)
    (tmp_path / "bare.env").write_text("GOJIRA_PROJECT=proj\n")
    site.post("/profiles", data={"name": "noapp", "stack_file": str(site.stack_file), "env_file": str(tmp_path / "bare.env")})
    assert "blob/v1.10.0/docs/github-app-setup.md" in site.get("/p/noapp").text
    assert asked == [1, 1] and len(calls) == 1


def test_a_latest_lookup_that_fails_is_a_sentence_naming_the_pin(tmp_path, monkeypatch):
    calls = []
    site = _site(tmp_path, monkeypatch, _fake_fetch(calls), stack_text=NO_VERSION,
                 latest=lambda: (_ for _ in ()).throw(ToolError("could not list the releases of gojira: no network")))
    env = _env_with_an_app(tmp_path)
    r = site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)},
                  follow_redirects=False)
    assert r.status_code == 303                                   # the profile is saved regardless
    assert "The newest Gojira release, fetched on the press" in site.get("/p/sandbox").text
    r = site.post("/p/sandbox/install-gojira", follow_redirects=False)
    assert r.status_code == 422 and "no network" in r.text and "gojira.version" in r.text and calls == []


def test_an_installed_gojira_older_than_the_fetched_release_is_told_so(tmp_path, monkeypatch):
    k = FakeKubectl(ready={"gojira": (1, 1)})
    k.ns_set.add("gojira")
    k.configmaps[("gojira", "gojira-install")] = {"GOJIRA_VERSION": "v1.9.0"}
    site = _site(tmp_path, monkeypatch, _fake_fetch([]), stack_text=NO_VERSION, latest=lambda: "v1.10.0", kubectl=k)
    site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file)})
    page = site.get("/p/sandbox").text
    assert "v1.9.0" in page and "the newest release is <span class=\"mono\">v1.10.0</span>" in page
    assert "installs v1.10.0" in page                             # Run install.sh again, said for what it does
    k.configmaps[("gojira", "gojira-install")] = {"GOJIRA_VERSION": "v1.10.0"}
    page = site.get("/p/sandbox").text
    assert "the newest release is" not in page                    # running the newest: nothing to say


def test_the_newest_release_is_the_highest_tag_not_the_last_listed():
    from stack.ui import newest_gojira_tag
    text = ("aaa\trefs/tags/v1.9.0\nbbb\trefs/tags/v1.10.0\nccc\trefs/tags/v1.10.0^{}\n"
            "ddd\trefs/tags/latest\neee\trefs/tags/v1.2.0\nfff\trefs/heads/main\n")
    assert newest_gojira_tag(text) == "v1.10.0"
    try:
        newest_gojira_tag("aaa\trefs/heads/main\n")
    except ToolError as exc:
        assert "no release tag" in str(exc)
    else:
        raise AssertionError("no tags should be a refusal, not a blank")


def test_a_fetch_that_fails_is_a_sentence_on_the_press_not_a_broken_add(tmp_path, monkeypatch):
    def fetch(version, dest):
        raise ToolError(f"could not fetch Gojira {version}: no such tag")
    site = _site(tmp_path, monkeypatch, fetch)
    env = tmp_path / "gojira.env"
    env.write_text("GOJIRA_PROJECT=proj\n")
    r = site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)},
                  follow_redirects=False)
    assert r.status_code == 303                                   # the profile is saved regardless
    r = site.post("/p/sandbox/install-gojira", follow_redirects=False)
    assert r.status_code == 422 and "no such tag" in r.text


def test_a_failed_fetch_on_a_pinned_file_names_the_pin_not_a_missing_one(tmp_path, monkeypatch):
    """Inkling's one finding on the first cut: the refusal said the file named no
    gojira.version while the same page named v1.3.1."""
    def fetch(version, dest):
        raise ToolError(f"could not fetch Gojira {version}: no such tag")
    site = _site(tmp_path, monkeypatch, fetch)                    # STACK pins v1.3.1
    env = _env_with_an_app(tmp_path)
    site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)})
    r = site.post("/p/sandbox/install-gojira", follow_redirects=False)
    assert r.status_code == 422 and "no such tag" in r.text
    assert "pins gojira.version: v1.3.1" in r.text and "names no gojira.version" not in r.text


def test_a_release_published_after_the_page_named_one_is_said_on_the_run(tmp_path, monkeypatch):
    """The page says what the press installs from what is fetched; the press looks
    the newest up again. One published in between is installed and said."""
    calls, newest = [], ["v1.9.0"]
    site = _site(tmp_path, monkeypatch, _fake_fetch(calls), stack_text=NO_VERSION, latest=lambda: newest[0])
    env = _env_with_an_app(tmp_path)
    site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)})
    assert "Gojira v1.9.0, the newest release" in site.get("/p/sandbox").text
    newest[0] = "v1.10.0"
    r = site.post("/p/sandbox/install-gojira", follow_redirects=False)
    assert r.status_code == 303, r.text
    assert [v for v, _ in calls] == ["v1.9.0", "v1.10.0"]
    line = "v1.10.0 was published after the page named v1.9.0; installing it"
    deadline = time.monotonic() + 10
    while line not in (page := site.get(r.headers["location"]).text) and time.monotonic() < deadline:
        time.sleep(0.05)                                          # the run's thread writes the line
    assert line in page
