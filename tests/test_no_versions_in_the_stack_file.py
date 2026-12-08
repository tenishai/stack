"""The stack file stops carrying versions (the fourth hand-fiddling item):
`image:` is a registry path, `releases:` says where versions come from, and
the pin lives in the deploy repo — Gojira's to move, the installer's to keep."""

import pytest
import yaml

from stack.clients import AppRow, ToolError
from stack.model import App, Stack
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeCrane, FakeGitHub, FakeGojira, FakeKubectl

D1 = "sha256:" + "1" * 64
D2 = "sha256:" + "2" * 64
D3 = "sha256:" + "3" * 64


def _stack(apps):
    return Stack.model_validate({
        "cluster": {"name": "gojira-sandbox", "gcp_project": "proj", "location": "us-central1"},
        "apps": apps,
    })


def _upstream(home):
    up = home / "repos" / "kobo"
    (up / "k8s" / "base").mkdir(parents=True)
    (up / "gojira.yaml").write_text("app: kobo\nclass: web\nport: 8080\n")
    (up / "k8s" / "base" / "deployment.yaml").write_text("kind: Deployment\n")


def _run(home, stack, *, github, crane, kubectl=None, gojira=None, verb="install", to=""):
    clients = Clients(gojira=gojira or FakeGojira(), kubectl=kubectl or FakeKubectl(), github=github, crane=crane)
    lines = []
    o = Options(stack_dir=home, repo_root=home / "repos", poll_seconds=0, pr_wait_seconds=0.5,
                rollout_seconds=0.5, bootstrap_seconds=0.5, say=lines.append, merge_setup_prs=True)
    inst = Installer(stack, clients, o)
    report = inst.install() if verb == "install" else inst.upgrade(["kobo"], to)
    return inst, report, lines


KOBO = {"name": "kobo", "repo": "tenishai/kobo", "image": "r.example/apps/kobo",
        "releases": "ghcr.io/tenishai/kobo", "deploy_repo": "acme/kobo-deploy"}


# --- the model ---------------------------------------------------------------

def test_the_file_may_name_no_version_and_the_old_shape_still_reads():
    app = App.model_validate(KOBO)
    assert not app.pinned and not app.carries_version and app.version == ""
    old = App.model_validate({**KOBO, "image": "r.example/apps/kobo:v0.3.98", "source_image": "ghcr.io/tenishai/kobo"})
    assert old.releases == "ghcr.io/tenishai/kobo" and old.source_image == old.releases   # the old name maps
    assert old.version == "v0.3.98" and old.pinned and old.carries_version            # a tag is a pin on purpose
    assert App.model_validate({**KOBO, "version": "v0.3.99"}).pinned
    with pytest.raises(ValueError, match="version: is a tag at releases:"):
        App.model_validate({"name": "x", "repo": "o/x", "image": "r/x", "deploy_repo": "o/x-d", "version": "v1"})
    with pytest.raises(ValueError, match="no tag and the app names no releases"):
        App.model_validate({"name": "x", "repo": "o/x", "image": "r/x", "deploy_repo": "o/x-d"})
    with pytest.raises(ValueError, match="pin a release with version:"):
        App.model_validate({**KOBO, "releases": "ghcr.io/tenishai/kobo:v1"})


def test_the_example_carries_no_versions():
    from pathlib import Path
    root = Path(__file__).parent.parent
    s = Stack.load(root / "examples" / "stack.yaml",
                   {"org": "myorg", "project": "p", "region": "us-central1", "cluster": "c"})
    for app in s.apps:
        assert app.releases.startswith("ghcr.io/tenishai/") and app.image == app.releases, app.name
        assert not app.pinned, f"{app.name}: the example pins a version"


# --- install: a fresh deploy repo gets the newest release ------------------------

def test_a_fresh_deploy_repo_gets_the_newest_release_copied_in_and_the_roll_waits_for_it(tmp_path):
    _upstream(tmp_path)
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.3.98": D1, "ghcr.io/tenishai/kobo:v0.3.99": D2})
    crane.tags_by["ghcr.io/tenishai/kobo"] = ["v0.3.98", "3361944", "v0.3.99", "latest"]
    github = FakeGitHub()
    kubectl = FakeKubectl(images={"kobo": f"r.example/apps/kobo@{D2}"})
    inst, report, lines = _run(tmp_path, _stack([KOBO]), github=github, crane=crane, kubectl=kubectl)
    text = github.repos["acme/kobo-deploy"]["gojira.yaml"]
    doc = yaml.safe_load(text)
    assert doc["image"] == f"r.example/apps/kobo:v0.3.99@{D2}" and doc["releases"] == "ghcr.io/tenishai/kobo"
    assert f"image: r.example/apps/kobo:v0.3.99@{D2}   # v0.3.99, the newest release" in text
    assert ("ghcr.io/tenishai/kobo:v0.3.99", "r.example/apps/kobo:v0.3.99") in crane.copied   # into the install registry
    assert inst._pins["kobo"] == D2                                                       # what wait_rolled waited for
    assert any("copied ghcr.io/tenishai/kobo:v0.3.99" in ln for ln in lines)


def test_a_rerun_keeps_the_pin_gojira_landed_in_the_deploy_repo(tmp_path):
    """The hazard of 2026-12-08: the file said v0.3.98, Gojira's page had moved the
    deploy repo to v0.3.99, and the next Install press would have written the
    file's pin back. Now the file says nothing, and the repo's line stays word
    for word — comment included — even though a newer release exists."""
    _upstream(tmp_path)
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.3.99": D2, "ghcr.io/tenishai/kobo:v0.4.0": D3})
    crane.tags_by["ghcr.io/tenishai/kobo"] = ["v0.3.99", "v0.4.0"]
    line = f"image: r.example/apps/kobo@{D2}   # v0.3.99, set on Gojira by kyle (2026-12-08)"
    github = FakeGitHub(repos={"acme/kobo-deploy": {
        "gojira.yaml": f"app: kobo\n{line}\nreleases: ghcr.io/tenishai/kobo\n",
        "k8s/base/deployment.yaml": "kind: Deployment\n"}})
    kubectl = FakeKubectl(images={"kobo": f"r.example/apps/kobo@{D2}"})
    inst, report, lines = _run(tmp_path, _stack([KOBO]), github=github, crane=crane, kubectl=kubectl)
    text = github.repos["acme/kobo-deploy"]["gojira.yaml"]
    assert line in text and D3 not in text
    assert not crane.copied and inst._pins["kobo"] == D2
    assert any("the deploy repo's pin is kept (v0.3.99, set on Gojira by kyle (2026-12-08))" in ln for ln in lines)


def test_version_pins_on_purpose_even_when_newer_exists(tmp_path):
    _upstream(tmp_path)
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.3.98": D1, "ghcr.io/tenishai/kobo:v0.3.99": D2})
    crane.tags_by["ghcr.io/tenishai/kobo"] = ["v0.3.98", "v0.3.99"]
    github = FakeGitHub(repos={"acme/kobo-deploy": {
        "gojira.yaml": f"app: kobo\nimage: r.example/apps/kobo@{D2}   # v0.3.99\n",
        "k8s/base/deployment.yaml": "kind: Deployment\n"}})
    kubectl = FakeKubectl(images={"kobo": f"r.example/apps/kobo@{D1}"})
    _run(tmp_path, _stack([{**KOBO, "version": "v0.3.98"}]), github=github, crane=crane, kubectl=kubectl)
    text = github.repos["acme/kobo-deploy"]["gojira.yaml"]
    assert f"image: r.example/apps/kobo:v0.3.98@{D1}   # v0.3.98, pinned by the stack file" in text


def test_a_fresh_install_without_crane_says_so(tmp_path):
    _upstream(tmp_path)
    with pytest.raises(ToolError, match="needs crane"):
        _run(tmp_path, _stack([KOBO]), github=FakeGitHub(), crane=None)


# --- upgrade: to the newest, or to the tag named ---------------------------------

def test_upgrade_goes_to_the_newest_release_or_the_tag_named(tmp_path):
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.3.98": D1, "ghcr.io/tenishai/kobo:v0.3.99": D2,
                               "ghcr.io/tenishai/kobo:v0.4.0": D3})
    crane.tags_by["ghcr.io/tenishai/kobo"] = ["v0.3.98", "v0.3.99", "v0.4.0"]
    github = FakeGitHub(repos={"acme/kobo-deploy": {"gojira.yaml": f"image: r.example/apps/kobo@{D1}   # v0.3.98\n"}})
    kubectl = FakeKubectl(images={"kobo": f"r.example/apps/kobo@{D2}"})
    _run(tmp_path, _stack([KOBO]), github=github, crane=crane, kubectl=kubectl, gojira=gojira, verb="upgrade", to="v0.3.99")
    assert gojira.calls[-1] == f"upgrade:1:r.example/apps/kobo:v0.3.99@{D2}"
    kubectl.images["kobo"] = f"r.example/apps/kobo@{D3}"
    _run(tmp_path, _stack([KOBO]), github=github, crane=crane, kubectl=kubectl, gojira=gojira, verb="upgrade")
    assert gojira.calls[-1] == f"upgrade:1:r.example/apps/kobo:v0.4.0@{D3}"   # nothing named: the newest
    with pytest.raises(ToolError, match="for one app"):
        Installer(_stack([KOBO, {**KOBO, "name": "bab", "deploy_repo": "acme/bab-deploy"}]),
                  Clients(gojira=gojira, kubectl=kubectl, github=github, crane=crane),
                  Options(stack_dir=tmp_path, repo_root=tmp_path, say=lambda s: None)).upgrade([], "v0.4.0")


# --- from the black-box run on 70d7540: two questions, answered in code ---------

def test_the_old_name_and_the_new_may_not_disagree():
    both = App.model_validate({**KOBO, "source_image": "ghcr.io/tenishai/kobo"})   # equal: fine
    assert both.releases == "ghcr.io/tenishai/kobo"
    with pytest.raises(ValueError, match="the two disagree"):
        App.model_validate({**KOBO, "source_image": "ghcr.io/other/kobo"})


def test_a_digest_pin_with_releases_upgrades_to_that_digest_not_the_newest(tmp_path):
    """The old shape pinned by digest alone, with releases: beside it: the file's
    want is that digest. Before, the newest release was resolved, copied in, and
    then refused as a moved tag; Gojira was never asked."""
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.4.0": D3, f"r.example/apps/kobo@{D2}": D2})
    crane.tags_by["ghcr.io/tenishai/kobo"] = ["v0.4.0"]
    github = FakeGitHub(repos={"acme/kobo-deploy": {"gojira.yaml": f"image: r.example/apps/kobo@{D1}   # old\n"}})
    kubectl = FakeKubectl(images={"kobo": f"r.example/apps/kobo@{D2}"})
    _run(tmp_path, _stack([{**KOBO, "image": f"r.example/apps/kobo@{D2}"}]), github=github, crane=crane,
         kubectl=kubectl, gojira=gojira, verb="upgrade")
    assert gojira.calls[-1] == f"upgrade:1:r.example/apps/kobo@{D2}" and not crane.copied


def test_a_moved_tag_is_refused_before_anything_is_copied(tmp_path):
    crane = FakeCrane(digests={"ghcr.io/tenishai/kobo:v0.3.98": D3})
    with pytest.raises(ToolError, match="tag moved"):
        _run(tmp_path, _stack([{**KOBO, "image": f"r.example/apps/kobo:v0.3.98@{D1}"}]), github=FakeGitHub(),
             crane=crane, gojira=FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")]), verb="upgrade")
    assert not crane.copied
