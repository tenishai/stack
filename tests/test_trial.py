"""Try it without GitHub: the trial recipe and the one question that picks it.

The add form asks one question, with or without GitHub, and picks one of two
recipes that ship with the installer: examples/stack.yaml (your organization
and a GitHub App) or examples/stack-trial.yaml (`github: false`: no
organization, no App, no repository). Everything else follows from the file:
the page asks three things instead of four and shows no App card, Check has no
GitHub rows and needs no gh, and the apps' upstream files are read anonymously
from their public repos. Every test here fails at 5bac875 (no recipe, no key,
no reader, no question)."""

from pathlib import Path

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient

from stack import site
from stack.clients import NO_GITHUB, PublicGitHub, ToolError, github_for
from stack.model import Stack
from stack.preflight import check_github, check_tools
from stack.profiles import Profile, Profiles
from stack.runs import Runner, Target
from stack.steps import merge_contract
from stack.ui import make_app, shipped_stack_file
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl

ROOT = Path(__file__).resolve().parent.parent
TRIAL = ROOT / "examples" / "stack-trial.yaml"
FULL = ROOT / "examples" / "stack.yaml"
THREE = {"project": "my-proj", "region": "us-central1", "cluster": "gojira-sandbox"}


def test_the_trial_recipe_reads_with_three_values_and_makes_no_repository():
    stack = Stack.load(TRIAL, THREE)
    assert stack.github is False
    assert [a.name for a in stack.apps] == ["litellm", "cabal", "liminal", "kobo"]
    assert all(a.from_contract and not a.connected_repo for a in stack.apps)
    text = TRIAL.read_text()
    assert "{org}" not in text and "{app_pem}" not in text
    # the same apps as the full recipe, in the same order: only GitHub differs
    assert [a.name for a in Stack.load(FULL, {**THREE, "org": "acme"}).apps] == [a.name for a in stack.apps]


def test_the_trial_room_config_names_no_github():
    stack = Stack.load(TRIAL, THREE)
    kobo = next(a for a in stack.apps if a.name == "kobo")
    assert set(kobo.secrets) == {"kobo-config", "kobo-cabal"}     # no kobo-github: no App key to mount
    # and the contract leaves kobo's own mounts alone: since kobo 0.3.109 its key
    # mount is optional (tenishai/kobo#671), so a pod with no Secret still starts
    assert "secret_mounts" not in kobo.contract
    upstream = {"secret_mounts": [{"name": "kobo-config", "path": "/config/config.yaml", "key": "config.yaml"},
                                  {"name": "kobo-github", "path": "/secrets/github/private-key.pem",
                                   "key": "private-key.pem", "optional": True}]}
    merge_contract(upstream, kobo.contract)
    assert [m.get("optional") for m in upstream["secret_mounts"]] == [None, True]   # kobo's list stands
    src = kobo.secrets["kobo-config"]["config.yaml"]
    text = (TRIAL.parent / src.arg).read_text()
    assert site.tokens_in(text) <= {"project", "region", "cluster", "operator", "gojira_token", "database_url"}
    doc = yaml.safe_load(site.fill(text, {**THREE, "operator": "me@example.com", "gojira_token": "t"}))
    # an empty organization, said: kobo's default is "example-org", which its
    # bootstrap would try to make a config repo in
    assert doc["github_org"] == ""
    for key in ("org_repo", "skills_repo", "github_app_id", "github_app_installation_id",
                "github_app_private_key_path"):
        assert key not in doc, key
    assert doc["skills_bucket"] and doc["personas_bucket"]   # no org to default them from
    assert doc["skills_publish_external"] is True       # kobo's bootstrap makes no skills repo
    assert doc["allow_unauthenticated"] is True and doc["operators"] == ["me@example.com"]
    # an open room cannot tell callers apart: without a home person every caller is
    # nobody (no Admin section, agents made by "Unknown"; trial run 3, kobo 0.3.109)
    assert doc["home_person"] == "me@example.com" and doc["admin_panel"] is True


def test_github_false_refuses_an_app_that_needs_github():
    base = {"cluster": {"name": "c", "gcp_project": "p", "location": "r"}, "github": False}
    app = {"name": "a", "repo": "o/a", "image": "ghcr.io/o/a", "releases": "ghcr.io/o/a"}
    Stack.model_validate({**base, "apps": [app]})
    with pytest.raises(ValueError, match="deploy_repo"):
        Stack.model_validate({**base, "apps": [{**app, "deploy_repo": "o/a-deploy"}]})
    with pytest.raises(ValueError, match="no image"):
        Stack.model_validate({**base, "apps": [{"name": "a", "repo": "o/a"}]})
    with pytest.raises(ValueError, match="app_pem"):
        Stack.model_validate({**base, "apps": [{**app, "secrets": {"s": {"k": "file:{app_pem}"}}}]})


def test_the_page_tells_the_recipes_apart_from_their_text():
    assert site.no_github(TRIAL) is True
    assert site.no_github(FULL) is False
    assert site.needed(False) == ("project", "region", "cluster")
    assert Profile(name="t", stack_file=str(TRIAL), gcp_project="p", region="r", cluster="c").values_complete(False)
    assert not Profile(name="t", stack_file=str(FULL), gcp_project="p", region="r", cluster="c").values_complete()


def test_check_on_the_trial_needs_no_gh_and_asks_github_nothing():
    stack = Stack.load(TRIAL, THREE)
    target = Target(stack_file=TRIAL)
    tools = [c.what for c in check_tools(stack, target, which=lambda t: f"/bin/{t}")]
    assert "gh" not in tools and "kubectl" in tools
    gh = FakeGitHub()
    gh.user = ""                                       # not logged in: a trial row must not ask
    rows = check_github(stack, gh)
    assert all(r.status == "ok" for r in rows), rows
    assert rows[0].what == "GitHub" and "no repositories" in rows[0].detail
    assert {r.what for r in rows[1:]} == {f"{a.name}: no repository" for a in stack.apps}
    assert gh.calls == []
    # the full recipe still asks
    assert "gh" in [c.what for c in check_tools(Stack.load(FULL, {**THREE, "org": "acme"}), target,
                                                which=lambda t: f"/bin/{t}")]


def _public(routes: dict[str, tuple[int, object]]) -> tuple[PublicGitHub, list[str]]:
    asked: list[str] = []

    def handle(req: httpx.Request) -> httpx.Response:
        asked.append(str(req.url))
        status, body = routes.get(str(req.url), (404, {"message": "Not Found"}))
        return httpx.Response(status, json=body) if not isinstance(body, str) else httpx.Response(status, text=body)

    return PublicGitHub(http=httpx.Client(transport=httpx.MockTransport(handle))), asked


def test_the_public_reader_reads_files_anonymously_and_writes_nothing():
    gh, asked = _public({
        "https://raw.githubusercontent.com/tenishai/kobo/HEAD/gojira.yaml": (200, "app: kobo\n"),
        "https://api.github.com/repos/tenishai/kobo/contents/k8s/base": (
            200, [{"name": "pvc.yaml", "type": "file"}, {"name": "sub", "type": "dir"}]),
        "https://api.github.com/repos/tenishai/kobo": (200, {"full_name": "tenishai/kobo"}),
        "https://api.github.com/repos/tenishai/busy/contents/k8s/base": (403, {"message": "rate limit"}),
    })
    assert gh.read_file("tenishai/kobo", "gojira.yaml") == "app: kobo\n"
    assert asked[-1].startswith("https://raw.githubusercontent.com/")     # a file costs no API call
    assert gh.list_dir("tenishai/kobo", "k8s/base") == ["pvc.yaml"]
    assert gh.repo_exists("tenishai/kobo") and not gh.repo_exists("tenishai/nope")
    with pytest.raises(ToolError, match="no gojira.yaml"):
        gh.read_file("tenishai/nope", "gojira.yaml")
    with pytest.raises(ToolError, match="60 API calls an hour"):
        gh.list_dir("tenishai/busy", "k8s/base")
    for write in (lambda: gh.create_repo("o/r"), lambda: gh.push_files("o/r", {}, "m"),
                  lambda: gh.open_pr("o/r", {}, "t", "b", "x"), lambda: gh.login(),
                  lambda: gh.installation_id("1", "k.pem", "o")):
        with pytest.raises(ToolError) as exc:
            write()
        assert str(exc.value) == NO_GITHUB
    assert gh.orgs() == [] and gh.org_access("o") == NO_GITHUB


def test_an_install_speaks_to_the_github_its_stack_file_names(monkeypatch):
    from stack import clients
    seen = []
    assert isinstance(github_for(Stack.load(TRIAL, THREE)), PublicGitHub)
    github_for(Stack.load(FULL, {**THREE, "org": "acme"}), {"A": "1"}, gh=lambda env: seen.append(env))
    assert seen == [{"A": "1"}]
    # gh as the operator stays the default for the full recipe
    monkeypatch.setattr(clients, "GhCLI", lambda env: ("gh", env))
    assert github_for(Stack.load(FULL, {**THREE, "org": "acme"}), {"B": "2"}) == ("gh", {"B": "2"})


# --- the page ---------------------------------------------------------------

EXAMPLE = ("PROJECT=my-gcp-project\nREGION=us-central1\nCLUSTER=gojira-sandbox\n"
           "GOJIRA_GITHUB_APP_ID=1234567\nGOJIRA_GITHUB_APP_PEM=./github-app.pem\nGOJIRA_TERRAFORM=\n"
           "GOJIRA_ENVIRONMENT_CLUSTERS=\nGOJIRA_GRANTABLE_ROLES=\nGOJIRA_GRANTABLE_CLUSTER_ROLES=\n")


def _page(tmp_path, stack_file: Path, **values):
    gojira = tmp_path / "gojira"
    gojira.mkdir()
    (gojira / "gojira.env.example").write_text(EXAMPLE)
    env_file = tmp_path / "cfg" / "gojira.env"
    profiles = tmp_path / "profiles.yaml"
    book = Profiles()
    book.put(Profile(name="t", stack_file=str(stack_file), env_file=str(env_file), gojira_repo=str(gojira), **values))
    book.save(profiles)
    gh = FakeGitHub()
    gh.user_orgs = ["acme"]
    upstream = {"tenishai/litellm-deploy": {"gojira.yaml": "app: litellm\n"},
                "tenishai/cabal": {"gojira.yaml": "app: cabal\n"},
                "tenishai/liminal": {"gojira.yaml": "app: liminal\n"},
                "tenishai/kobo": {"gojira.yaml": "app: kobo\ncluster_roles: [kobo-room]\n"}}
    public = FakeGitHub(repos=upstream)
    app = make_app(profiles, Runner(), github=lambda **kw: gh, public=lambda **kw: public,
                   kubectl=lambda **kw: FakeKubectl(), gcloud=lambda **kw: FakeGcloud(projects=[]))
    return TestClient(app), profiles, env_file, gh, public


def test_the_add_form_asks_the_one_question_and_picks_the_recipe(tmp_path):
    client, profiles, *_ = _page(tmp_path, FULL)
    form = client.get("/").text
    assert "The stack lets you spin up AI agents and coordinate them." in form  # what the stack is, first
    # The trial is the default and can be chosen; the page says what it lacks
    assert 'name="github" value="no" checked>' in form
    assert 'name="github" value="yes">' in form
    assert "disabled" not in form.split('name="github"')[1].split("</div>")[0]
    assert "coming soon" not in form
    assert "making your own agents needs GitHub for now" in form
    client.post("/profiles", data={"name": "quick", "github": "no"}, follow_redirects=False)
    client.post("/profiles", data={"name": "full", "github": "yes"}, follow_redirects=False)
    book = Profiles.load(profiles)
    assert book.get("quick").stack_file == shipped_stack_file(trial=True) == str(TRIAL)
    assert book.get("full").stack_file == shipped_stack_file() == str(FULL)


def test_the_trial_page_asks_three_things_and_shows_no_app_card(tmp_path):
    client, _, env_file, gh, public = _page(tmp_path, TRIAL)
    page = client.get("/p/t").text
    assert "Three things" in page and 'name="org"' not in page
    assert "GitHub App id" not in page                 # no App card
    r = client.post("/p/t/values", data={"gcp_project": "my-proj", "region": "us-central1",
                                         "cluster": "gojira-sandbox"}, follow_redirects=False)
    assert r.status_code == 303, r.text
    env = env_file.read_text()
    assert "PROJECT=my-proj" in env and "GOJIRA_GRANTABLE_CLUSTER_ROLES=kobo-room" in env
    # no App: install.sh installs Gojira without one
    assert "GOJIRA_GITHUB_APP_ID=\n" in env and "GOJIRA_GITHUB_APP_PEM=\n" in env
    # the upstream contracts came from the public reader, gh was never asked
    assert gh.calls == []
    page = client.get("/p/t").text
    assert "GitHub App id" not in page and "needs values for" not in page


def test_the_full_recipe_still_asks_the_organization(tmp_path):
    client, *_ = _page(tmp_path, FULL)
    page = client.get("/p/t").text
    assert "Four things" in page and 'name="org"' in page
    r = client.post("/p/t/values", data={"gcp_project": "p", "region": "r", "cluster": "c"})
    assert r.status_code == 422 and "all four are needed" in r.text
