"""An upgrade is one call to Gojira (gojira#178, from v1.5.0): the installer
asks, Gojira copies, pins, applies and waits, and the installer reads the
receipt off the cluster. An older Gojira without the route gets the pin
landed from here as before."""

from stack.clients import AppRow, ToolError
from tests.fakes import FakeCrane, FakeGitHub, FakeGojira, FakeKubectl
from tests.test_upgrade import GOJIRA_YAML, NEW_DIGEST, _stack, _upgrade


def _parts(tmp_path):
    stack = _stack(tmp_path, [{"name": "kobo", "repo": "up/kobo", "deploy_repo": "org/kobo-deploy",
                               "image": "reg.example/apps/kobo:v2"}])
    github = FakeGitHub(repos={"org/kobo-deploy": {"gojira.yaml": GOJIRA_YAML}})
    kubectl = FakeKubectl(images={"kobo": f"reg.example/apps/kobo@{NEW_DIGEST}"})
    crane = FakeCrane(digests={"reg.example/apps/kobo:v2": NEW_DIGEST})
    return stack, github, kubectl, crane


def test_one_call_no_pin_pr_no_provision_and_the_receipt_is_the_cluster(tmp_path):
    stack, github, kubectl, crane = _parts(tmp_path)
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    _, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert f"upgrade:1:reg.example/apps/kobo:v2@{NEW_DIGEST}" in gojira.calls
    assert "provision:1" not in gojira.calls
    assert not any(c.startswith(("open_pr:", "push:")) for c in github.calls)
    assert github.repos["org/kobo-deploy"]["gojira.yaml"] == GOJIRA_YAML     # Gojira's commit, not ours
    assert any("one commit on org/kobo-deploy, no run" in ln for ln in lines)
    assert any("rolled, 1/1 pods" in ln for ln in lines) and any("upgraded" in ln for ln in lines)
    assert report.waited_on == []


def test_an_older_gojira_gets_the_pin_landed_from_here(tmp_path):
    stack, github, kubectl, crane = _parts(tmp_path)
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")], upgrade=False)
    _, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert any("older than v1.5.0" in ln for ln in lines)
    assert any(c.startswith("open_pr:") for c in github.calls) and "provision:1" in gojira.calls
    assert f"reg.example/apps/kobo@{NEW_DIGEST}" in github.repos["org/kobo-deploy"]["gojira.yaml"]


def test_a_refusal_from_gojira_stops_the_run_with_its_sentence(tmp_path):
    stack, github, kubectl, crane = _parts(tmp_path)
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    gojira.upgrade_error = ToolError("upgrade 1: Gojira refused: not the image kobo deploys")
    import pytest
    with pytest.raises(ToolError, match="not the image kobo deploys"):
        _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane)
    assert not any(c.startswith(("open_pr:", "push:")) for c in github.calls)


def test_rules_that_refused_gojiras_push_leave_a_pull_request_the_run_waits_on(tmp_path):
    stack, github, kubectl, crane = _parts(tmp_path)
    gojira = FakeGojira(apps=[AppRow(id=1, name="kobo", status="active")])
    url = "https://github.com/org/kobo-deploy/pull/7"
    gojira.upgrade_error = None
    gojira._apps[1].setup_pr_url = url
    gojira.sync_outcome[1] = "active"

    def refused(app_id, image):
        gojira.calls.append(f"upgrade:{app_id}:{image}")
        gojira._apps[app_id].status = "awaiting_pr"
        return gojira._apps[app_id]
    gojira.upgrade = refused
    github.states[url] = "merged"
    _, report, lines = _upgrade(tmp_path, stack, gojira=gojira, github=github, kubectl=kubectl, crane=crane,
                                merge_setup_prs=False)
    assert url in report.waited_on and any("rules refused Gojira's push" in ln for ln in lines)
