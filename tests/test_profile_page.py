"""The install page knows where you are. Three stages in the order a person does
them; the one they are on carries the page's one coloured button; a stage that
is done collapses to a line. Shaz, as the stranger on run #6 (2026-12-19), had
just installed Gojira and saw four kinds of button, release pickers for apps
that did not exist, and the Install box under the Runs table."""

from pathlib import Path

from fastapi.testclient import TestClient

from stack.clients import ToolError
from stack.model import App
from stack.runs import Run, Runner
from stack.ui import app_state, make_app
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl

NS = "gojira"


def _stack_file(tmp_path: Path) -> Path:
    f = tmp_path / "stack.yaml"
    f.write_text("""github: false
cluster: {name: gojira-sandbox, gcp_project: p, location: us-central1}
gojira: {namespace: gojira}
apps:
  - {name: litellm, repo: tenishai/litellm-deploy, image: ghcr.io/tenishai/litellm-deploy, releases: ghcr.io/tenishai/litellm-deploy}
  - {name: kobo, repo: tenishai/kobo, image: ghcr.io/tenishai/kobo, releases: ghcr.io/tenishai/kobo, door: "8090:80"}
""")
    return f


def _k8s(*, gojira: bool, apps: dict[str, tuple[int, int]] | None = None, images: dict[str, str] | None = None):
    k = FakeKubectl(ready={NS: (1, 1), **(apps or {})}, images=images)
    if gojira:
        k.ns_set.add(NS)
        k.configmaps[(NS, "gojira-install")] = {"GOJIRA_VERSION": "v1.10.4"}
    for ns in (apps or {}):
        k.ns_set.add(ns)
    return k


def _site(tmp_path, kubectl, runner=None):
    runner = runner or Runner()
    env = tmp_path / "gojira.env"
    env.write_text("PROJECT=p\nCLUSTER=gojira-sandbox\n")
    (tmp_path / "kubeconfig").write_text("")
    app = make_app(tmp_path / "p.yaml", runner, perform=lambda *a, **k: None, preflight=lambda s, t: [],
                   kubectl=lambda **kw: kubectl, github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: FakeGcloud(),
                   crane=lambda env: (_ for _ in ()).throw(ToolError("no crane in tests")))
    site = TestClient(app)
    site.post("/profiles", data={"name": "t", "stack_file": str(_stack_file(tmp_path)), "env_file": str(env),
                                 "kubeconfig": str(tmp_path / "kubeconfig")})
    site.runner = runner
    return site


def _buttons(page: str) -> list[tuple[str, str]]:
    """The page's buttons, in order, as (class, label); the one coloured button is the one without a class."""
    import re
    stages = page.split('<details class="profile">')[0]          # the stages, not the settings fold's Save
    return [(m.group(1) or "", re.sub(r"<[^>]+>", "", m.group(2)).strip())
            for m in re.finditer(r'<button type="submit"(?: class="([a-z]+)")?[^>]*>(.*?)</button>', stages, re.S)]


def test_before_gojira_the_button_is_install_gojira_and_the_apps_wait(tmp_path):
    page = _site(tmp_path, _k8s(gojira=False)).get("/p/t").text
    coloured = [label for cls, label in _buttons(page) if cls == ""]
    assert coloured == ["Run check", "Install Gojira"]           # nothing coloured in the apps stage yet
    assert "Install the apps" in page and "0 of 2 installed" in page and "Install all 2</button>" not in page
    assert "After Gojira:" in page
    assert page.index("Run check") < page.index("Install Gojira") < page.index("Install the apps")
    assert "after the install" in page                             # no release picker for an app that is not there
    assert "Gojira holds the pin" not in page and "no repository" in page


def test_with_gojira_up_and_no_apps_the_one_button_is_install_all(tmp_path):
    page = _site(tmp_path, _k8s(gojira=True)).get("/p/t").text
    assert "v1.10.4 is on this cluster" in page and "is-done" in page
    coloured = [label for cls, label in _buttons(page) if cls == ""]
    assert coloured == ["Run check", "Install all 2"]
    assert ("Reinstall with changed settings", ) == tuple(label for cls, label in _buttons(page) if cls == "quiet" and "Reinstall" in label)
    assert "0 of 2 installed" in page
    assert page.index("Install all 2") < page.index("<th>Releases</th>")   # the press before the table, not under History
    assert 'hx-get="/p/t/state/litellm"' in page                        # each row reads its own state after the page


def test_with_every_app_there_the_stage_collapses_and_install_folds(tmp_path):
    k = _k8s(gojira=True, apps={"litellm": (1, 1), "kobo": (1, 1)})
    page = _site(tmp_path, k).get("/p/t").text
    assert "2 installed" in page and page.count("rail-ok is-done") == 2
    coloured = [label for cls, label in _buttons(page) if cls == ""]
    assert coloured == ["Run check", "Open kobo"]                 # the one thing left to press is the room
    assert "Everything in the file is running. Next: Open kobo to use it." in page
    assert "<summary>Install again</summary>" in page and "Tick an app to provision it again" in page
    assert "Install all 2</button>" not in page
    assert 'hx-get="/p/t/tags/kobo"' in page                       # releases are for apps that are there


def test_an_apps_state_is_read_from_the_cluster_into_its_row(tmp_path):
    k = _k8s(gojira=True, apps={"litellm": (1, 1), "kobo": (0, 1)},
             images={"litellm": "us-docker.pkg.dev/p/apps/litellm:v0.1.0@sha256:" + "a" * 64,
                     "kobo": "us-docker.pkg.dev/p/apps/kobo@sha256:" + "b" * 64})
    site = _site(tmp_path, k)
    litellm = site.get("/p/t/state/litellm").text
    assert ">running<" in litellm and "v0.1.0" in litellm and "1/1 ready" in litellm and "Open" not in litellm   # no door
    kobo = site.get("/p/t/state/kobo").text
    assert ">starting<" in kobo and "sha256:bbbbbbbbbbbb" in kobo and "0/1 ready" in kobo and "Open" not in kobo
    k.ready["kobo"] = (1, 1)
    kobo = site.get("/p/t/state/kobo").text
    assert ">running<" in kobo and 'action="/p/t/open/kobo"' in kobo    # it answers and the file gives it a door
    assert ">not installed<" in site.get("/p/t/state/litellm").text if k.ns_set.discard("litellm") is None else False
    assert site.get("/p/t/state/nope").status_code == 404


def test_the_state_words_cover_every_shape_the_cluster_answers():
    app = App.model_validate({"name": "kobo", "repo": "o/kobo", "image": "r/kobo:v1", "door": "8090:80"})
    k = FakeKubectl(ready={"kobo": (1, 2)}, images={"kobo": "r/kobo:v2"})
    assert app_state(k, app).word == "not installed"
    k.ns_set.add("kobo")
    s = app_state(k, app)
    assert (s.word, s.level, s.version, s.detail, s.open) == ("not all up", "warn", "v2", "1/2 ready", False)
    k.ready["kobo"] = (0, 0)
    assert (app_state(k, app).word, app_state(k, app).detail) == ("starting", "no pods yet")
    k.ready["kobo"] = (2, 2)
    assert (app_state(k, app).word, app_state(k, app).open) == ("running", True)
    setattr(k, "pods_ready", lambda ns, image="": (_ for _ in ()).throw(ToolError("context gone")))
    s = app_state(k, app)
    assert (s.word, s.level) == ("can't read the cluster", "fail") and "context gone" in s.detail


def test_a_check_older_than_the_last_install_is_said_to_be_stale(tmp_path):
    runner = Runner()
    check = Run(1, "t", "check", "preflight", started=10.0)
    check.add("ok", "Nothing is missing. Next: press Install on the t page.")
    check.finished, check.ok = 11.0, True
    install = Run(2, "t", "install.gojira", "Gojira (scripts/install.sh)", started=20.0)
    install.finished, install.ok = 30.0, True
    runner.runs = {1: check, 2: install}
    page = _site(tmp_path, _k8s(gojira=True), runner).get("/p/t").text
    assert "checked before the last install" in page and "rail-idle" in page
    assert "Nothing is missing. Next: press Install" not in page        # the old verdict is about a cluster that is gone
    assert 'class="quiet" >Check again' in page or 'class="quiet">Check again' in page   # a note, not the next press (cold read, 2026-12-19)
    assert "<h2>History</h2>" in page and page.index("Install all 2") < page.index("<h2>History</h2>")
    assert "Gojira is installed" in page                                 # history rows in the run's words
