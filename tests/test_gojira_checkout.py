"""The Gojira the page installs is the release the stack file names, fetched
once into a cache; the stranger clones nothing by hand (the stranger run,
2026-11-30: a "Gojira checkout" box nobody could explain)."""

from pathlib import Path

from fastapi.testclient import TestClient

from stack.clients import ToolError
from stack.runs import Runner
from stack.ui import make_app
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl

STACK = """gojira:
  namespace: gojira
  version: v1.3.1
cluster: {name: sandbox, gcp_project: proj, location: us-central1}
apps: []
"""


def _site(tmp_path, monkeypatch, fetch, stack_text=STACK):
    monkeypatch.setenv("STACK_CACHE", str(tmp_path / "cache"))
    (tmp_path / "stack.yaml").write_text(stack_text)
    app = make_app(tmp_path / "p.yaml", Runner(), perform=lambda *a, **k: None, preflight=lambda s, t: [],
                   kubectl=lambda *, env: FakeKubectl(), gcloud=lambda *, env: FakeGcloud(), fetch=fetch, github=lambda **kw: FakeGitHub())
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


def test_install_gojira_names_what_is_missing_when_the_stack_file_has_no_version(tmp_path, monkeypatch):
    calls = []
    site = _site(tmp_path, monkeypatch, _fake_fetch(calls), stack_text=STACK.replace("  version: v1.3.1\n", ""))
    env = tmp_path / "gojira.env"
    env.write_text("GOJIRA_PROJECT=proj\n")
    site.post("/profiles", data={"name": "sandbox", "stack_file": str(site.stack_file), "env_file": str(env)})
    r = site.post("/p/sandbox/install-gojira", follow_redirects=False)
    assert r.status_code == 422 and "gojira.version" in r.text and calls == []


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
