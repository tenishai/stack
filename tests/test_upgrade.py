"""Upgrade flow against fakes: the digest bump, the gate, and the roll."""

import time
from pathlib import Path

import pytest

from stack.clients import AppRow, ToolError, pods_summary
from stack.model import Stack
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeCrane, FakeGitHub, FakeGojira, FakeKubectl

ROOT = Path(__file__).parent.parent

OLD_DIGEST = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
NEW_DIGEST = "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
MOVED_DIGEST = "sha256:ccccccccccccccccbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"

GOJIRA_YAML = f"""image: reg.example/apps/kobo@{OLD_DIGEST}   # old
"""

GOJIRA_YAML_DATA = f"""image: reg.example/apps/kobo@{OLD_DIGEST}   # old
data_mount:
  pvc: kobo-data
"""


def _stack(tmp_path, apps, *, upgrade_gate="pr"):
    return Stack.model_validate({
        "cluster": {"name": "gojira-sandbox", "gcp_project": "proj", "location": "us-central1"},
        "apps": apps,
        "upgrade_gate": upgrade_gate,
    })


def _upgrade(tmp_path, stack, *, gojira=None, kubectl=None, github=None, crane=None,
             rollout_seconds=0.5, **opts):
    clients = Clients(
        gojira=gojira or FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")]),
        kubectl=kubectl or FakeKubectl(),
        github=github or FakeGitHub(),
        crane=crane,
    )
    lines = []
    o = Options(
        stack_dir=tmp_path,
        repo_root=tmp_path / "repos",
        poll_seconds=0,
        pr_wait_seconds=0.5,
        rollout_seconds=rollout_seconds,
        bootstrap_seconds=0.5,
        say=lines.append,
        **opts,
    )
    inst = Installer(stack, clients, o)
    return inst, inst.upgrade(["kobo"]), lines


def test_app_without_deploy_repo_is_skipped(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "image": "reg.example/apps/kobo:v2"}])
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    github = FakeGitHub()
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, crane=FakeCrane())
    assert any("upgrade skipped" in line for line in lines)
    assert gojira.calls == []
    assert github.calls == []


def test_already_at_the_digest_does_nothing(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": f"reg.example/apps/kobo@{NEW_DIGEST}"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": f"image: reg.example/apps/kobo@{NEW_DIGEST}   # old\n"}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    crane = FakeCrane(digests={f"reg.example/apps/kobo@{NEW_DIGEST}": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, crane=crane)
    assert any("nothing to do" in line for line in lines)
    assert not any(c.startswith("push:") for c in github.calls)
    assert not any(c.startswith("open_pr:") for c in github.calls)
    assert not any(c.startswith("provision:") for c in gojira.calls)


def test_a_deploy_line_pinned_by_tag_at_the_same_digest_does_nothing(tmp_path):
    """The install writes the deploy repo's image: by tag. Upgrade compares
    what that tag resolves to; re-pinning the same bytes by digest is not an
    upgrade (an Upgrade pressed on a live install opened one, 2026-11-09)."""
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": "image: reg.example/apps/kobo:v2   # by tag\n"}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, crane=crane)
    assert any("nothing to do" in line for line in lines)
    assert not any(c.startswith("open_pr:") for c in github.calls) and gojira.calls == []


def test_missing_digest_is_copied_from_source_image(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2", "source_image": "ghcr.io/up/kobo"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"ghcr.io/up/kobo:v2": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert ("ghcr.io/up/kobo:v2", "reg.example/apps/kobo:v2") in crane.copied
    assert any("upgraded" in line for line in lines)


def test_pr_gate_opens_a_pr_and_provisions_after_merge(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}], upgrade_gate="pr")
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)   # before gojira#178
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert any(c.startswith("open_pr:") for c in github.calls)
    assert "provision:1" in gojira.calls
    assert f"reg.example/apps/kobo@{NEW_DIGEST}" in github.repos["org/kobo-deploy"]["gojira.yaml"]
    assert any("upgraded" in line for line in lines)


def test_pr_gate_with_merge_pins_merges_its_own_pr(tmp_path):
    """The page's press is the review: the run merges the pin PR it opened
    and goes on, instead of waiting on a person (2026-11-09)."""
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": f"reg.example/apps/kobo@{NEW_DIGEST}"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    github.open_pr_state = "open"
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)   # before gojira#178
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={f"reg.example/apps/kobo@{NEW_DIGEST}": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl,
                                   crane=crane, merge_pins=True)
    assert any(c.startswith("open_pr:") for c in github.calls)
    assert any(c.startswith("merge:https://github.com/org/kobo-deploy/pull/") for c in github.calls), github.calls
    assert report.waited_on == [] and not any("waiting for someone" in line for line in lines)
    assert any("provision:1" == c for c in gojira.calls) and any("upgraded" in line for line in lines)


def test_push_gate_pushes_directly(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}], upgrade_gate="push")
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)   # before gojira#178
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert any(c.startswith("push:") for c in github.calls)
    assert not any(c.startswith("open_pr:") for c in github.calls)


def test_data_mount_is_refused_without_yes(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML_DATA}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})

    with pytest.raises(ToolError, match="kobo-data"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)

    inst, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane, yes=True)
    assert any("upgraded" in line for line in lines)


def test_a_moved_tag_is_refused(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": f"reg.example/apps/kobo:v2@{MOVED_DIGEST}"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})

    with pytest.raises(ToolError, match="tag moved"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)


def test_unknown_app_name_is_refused(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    clients = Clients(
        gojira=FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")]),
        kubectl=FakeKubectl(),
        github=FakeGitHub(),
        crane=FakeCrane(),
    )
    lines = []
    o = Options(stack_dir=tmp_path, repo_root=tmp_path / "repos", poll_seconds=0,
                pr_wait_seconds=0.5, rollout_seconds=0.5, bootstrap_seconds=0.5, say=lines.append)
    inst = Installer(stack, clients, o)
    with pytest.raises(ToolError, match="not in the stack file"):
        inst.upgrade(["nosuch"])


def test_a_closed_pin_pr_stops_the_upgrade(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}], upgrade_gate="pr")
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    github.open_pr_state = "closed"
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)   # before gojira#178
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})

    with pytest.raises(ToolError, match="closed"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)

def test_a_roll_that_never_lands_times_out(tmp_path):
    """The deployment never picks up the new digest: the upgrade stops with
    the Actions page, after the rollout window."""
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{OLD_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})

    with pytest.raises(ToolError, match="pods not on"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)


def test_a_failed_post_provision_run_stops_fast(tmp_path):
    """Probe E (Ember, notes 03/04): the pin's own contract-check failure is the
    latest run when the roll watch begins (it is the mark); the merge's run
    then goes in flight and fails, and its failure tuple EQUALS the mark. The
    mark alone cannot tell them apart — the watch's `saw_running` (it saw the
    run in flight under the watch) can. The upgrade stops with the Actions URL
    in a couple of polls, not after the whole rollout window: the old
    wait_rolled's fast-fail (stack#13), which the mark-only rule lost. Goes
    through the real upgrade path (_upgrade → upgrade_app → settle_setup_pr →
    wait_rolled), not the inner function: a later move or re-mark of the call
    in upgrade_app would be caught here (note 04)."""
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    github.runs["org/kobo-deploy"] = ("completed", "failure")   # the pin push's contract check
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{OLD_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)   # before gojira#178
    state = {"n": 0}
    def _poll(ns, name):
        state["n"] += 1
        if state["n"] == 1:
            github.runs["org/kobo-deploy"] = ("in_progress", "")
        elif state["n"] == 2:
            github.runs["org/kobo-deploy"] = ("completed", "failure")
        return kubectl.images.get("kobo", "")
    kubectl.deployed_image = _poll
    t0 = time.monotonic()
    with pytest.raises(ToolError, match="deploy run failed"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane,
                 rollout_seconds=3.0)
    # the stop arrives in a couple of polls, well under the 3 s rollout window
    assert time.monotonic() - t0 < 1.0


def test_rolled_means_the_new_pods_are_ready_not_the_old_one_still_terminating(tmp_path):
    """kobo on prod (2026-11-30): the setup PR's CI applied the deployment (its
    template named the new digest) and, under Recreate, the old pod began
    terminating; its containers still said ready, so "1/1 pods on <digest>"
    was reported while the new pod was Pending and the deploy run still in
    flight. Done is the NEW pods ready on the new image: the old pod, being
    deleted, is not counted, and a pod on the old image is not "ready"."""
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    new = f"reg.example/apps/kobo:v2@{NEW_DIGEST}"
    old = f"reg.example/apps/kobo@{OLD_DIGEST}"
    kubectl = FakeKubectl(images={"kobo": new})           # the template already names the new digest
    kubectl.pods_script["kobo"] = [
        [(False, old, [True])],                            # poll 0: the old pod, ready, on the OLD image
        [(True, old, [True])],                             # poll 1: the old pod terminating, still "ready"
        [(False, new, [False])],                           # poll 2: the new pod, not ready yet
        [(False, new, [True])],                            # poll 3: the new pod ready on the new image
    ]
    _, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane,
                                rollout_seconds=5.0)
    assert kubectl.pods_polls["kobo"] == 4                 # not done at polls 0, 1 or 2
    assert any("rolled, 1/1 pods" in ln for ln in lines)


def test_pods_summary_counts_the_deployments_live_pods_on_its_image():
    new, old = "reg/apps/kobo:v2@sha256:bbbb", "reg/apps/kobo@sha256:aaaa"
    rows = [(True, old, [True]),                 # terminating: not counted
            (False, new, [True]),                # the new pod, ready
            (False, new, [True, False]),         # a second new pod with a sidecar not ready
            (False, "reg/apps/openfga:v1", [True])]   # another deployment in the namespace
    assert pods_summary(rows, new) == (1, 2)
    assert pods_summary(rows) == (2, 3)          # namespace-wide, as the install's "N/N pods ready"
