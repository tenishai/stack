"""The add-profile form asks a name and offers a cluster; the rest is prefilled
and explained (the stranger run, 2026-11-30: twelve boxes labelled with flag
names and our own paths, and nothing on the page saying what any of them was)."""

import os
import stat
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from stack.clients import KubectlCLI
from stack.runs import Runner
from stack.ui import make_app
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl

ROOT = Path(__file__).parent.parent
SHIPPED = ROOT / "examples" / "stack.yaml"
GKE = "gke_acme-agents_us-central1_gojira-sandbox"


def _site(tmp_path, contexts=(GKE, "kind-kind"), accounts=("me@example.com",), account="me@example.com"):
    k = FakeKubectl()
    k.contexts = list(contexts)
    app = make_app(tmp_path / "p.yaml", Runner(),
                   perform=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("no run here")),
                   preflight=lambda s, t: [], kubectl=lambda *, env: k,
                   gcloud=lambda *, env: FakeGcloud(account=account, accounts=list(accounts)), github=lambda **kw: FakeGitHub())
    site = TestClient(app)
    site.profiles_path = tmp_path / "p.yaml"
    return site


def test_the_add_form_offers_the_clusters_kubectl_knows_and_prefills_the_rest(tmp_path):
    page = _site(tmp_path).get("/").text
    assert "A new cluster (the installer creates it)" in page
    assert f'<option value="{GKE}">' in page and '<option value="kind-kind">' in page
    assert 'name="stack_file"' not in page                   # the shipped stack file is read, not shown
    assert 'name="env_file"' not in page                     # the env file lives under the name, unasked
    assert 'name="kubeconfig"' not in page                   # the kubeconfig follows the cluster pick, unasked
    assert 'autocomplete="off"' in page and "pageshow" in page   # a reload never restores a removed box's text into another
    assert '<option value="me@example.com" selected>' in page   # the one account gcloud knows, picked
    assert 'name="repos"' not in page                        # --repos is a developer's, on settings only
    assert 'name="org"' not in page                          # the four are asked on the profile page's card
    for line in ("A short word for this install", "The Google account the installer acts as"):
        assert line in page
    assert 'name="cbl"' not in page                          # cabal is spoken to over HTTP; no binary to name


def test_a_name_alone_makes_a_profile_on_the_shipped_file_with_an_env_file_under_it(tmp_path):
    """The stranger asked why he had to look at a list he could not edit, and
    whether it mattered where the env file went. Neither is asked; the settings
    form still edits both for a profile with its own copies."""
    site = _site(tmp_path)
    r = site.post("/profiles", data={"name": "sandbox", "context": ""}, follow_redirects=False)
    assert r.status_code == 303
    saved = site.profiles_path.read_text()
    assert f"stack_file: {SHIPPED}" in saved
    assert "env_file: ~/.config/stack/sandbox/gojira.env" in saved
    assert "kubeconfig: ~/.kube-sandbox/config" in saved        # a new cluster gets a kubeconfig of its own
    settings = site.get("/p/sandbox").text
    assert 'name="stack_file"' in settings and 'name="env_file"' in settings and 'name="kubeconfig"' in settings
    assert 'name="repos"' in settings
    site.post("/profiles", data={"name": "own", "stack_file": str(SHIPPED), "env_file": "~/elsewhere/gojira.env"})
    assert "env_file: ~/elsewhere/gojira.env" in site.profiles_path.read_text()   # a typed path wins


def test_picking_a_gke_cluster_fills_the_three_it_names(tmp_path):
    site = _site(tmp_path)
    r = site.post("/profiles", data={"name": "sandbox", "stack_file": str(SHIPPED), "context": GKE},
                  follow_redirects=False)
    assert r.status_code == 303
    saved = site.profiles_path.read_text()
    assert "gcp_project: acme-agents" in saved and "region: us-central1" in saved and "cluster: gojira-sandbox" in saved
    assert "kubeconfig: ~/.kube/config" in saved                 # a known cluster: the machine's own kubeconfig
    assert "org:" not in saved or "org: ''" in saved          # the org is still the person's to say
    page = site.get("/p/sandbox").text
    assert 'value="acme-agents"' in page and 'value="gojira-sandbox"' in page   # the card shows them filled
    assert 'name="org"' in page                                                 # the settings form still edits the four


def test_a_typed_value_wins_over_the_picked_cluster_and_a_new_cluster_fills_nothing(tmp_path):
    site = _site(tmp_path)
    site.post("/profiles", data={"name": "mine", "stack_file": str(SHIPPED), "context": GKE, "region": "europe-west1"})
    assert "region: europe-west1" in site.profiles_path.read_text()
    site.post("/profiles", data={"name": "fresh", "stack_file": str(SHIPPED), "context": ""})
    text = site.profiles_path.read_text().split("name: fresh", 1)[1]
    assert "gojira-sandbox" not in text and "acme-agents" not in text


def test_several_accounts_are_a_pick_with_the_one_gcloud_uses_now_picked(tmp_path):
    """Shaz: "can we also have a picker for the google logins? Those are usually
    in the same place" — gcloud auth list names them and marks the active one."""
    site = _site(tmp_path, accounts=("me@example.com", "work@example.com"), account="work@example.com")
    page = site.get("/").text
    assert '<select name="cloud_account">' in page
    assert '<option value="me@example.com">me@example.com</option>' in page
    assert '<option value="work@example.com" selected>work@example.com (your current gcloud account)</option>' in page
    site.post("/profiles", data={"name": "sandbox", "context": "", "cloud_account": "me@example.com"})
    assert "cloud_account: me@example.com" in site.profiles_path.read_text()
    settings = site.get("/p/sandbox").text                      # the settings pick shows the profile's own
    assert '<option value="me@example.com" selected>' in settings


def test_an_account_gcloud_no_longer_lists_is_still_offered_on_settings(tmp_path):
    site = _site(tmp_path, accounts=("me@example.com",))
    site.post("/profiles", data={"name": "old", "context": "", "cloud_account": "gone@example.com"})
    assert '<option value="gone@example.com" selected>' in site.get("/p/old").text


def test_a_machine_without_kubectl_or_gcloud_still_renders_the_form(tmp_path):
    def missing(*, env):
        raise RuntimeError("not on PATH")
    app = make_app(tmp_path / "p.yaml", Runner(), perform=lambda *a, **kw: None, preflight=lambda s, t: [],
                   kubectl=missing, gcloud=missing, github=lambda **kw: FakeGitHub())
    page = TestClient(app).get("/").text
    assert "A new cluster (the installer creates it)" in page
    assert '<input type="text" name="cloud_account"' in page      # no gcloud: a box to type into, not an empty pick


def test_the_current_context_is_listed_by_name_not_as_a_star(tmp_path, monkeypatch):
    """kubectl's table marks the current context with `*`; the pick must carry
    its name (the live form offered a cluster called "*")."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = "#!/bin/bash\n"
    script += 'if [[ "$*" == *"-o name"* ]]; then printf \'gke_a_r_one\\ngke_a_r_two\\n\'; exit 0; fi\n'
    script += 'if [[ "$*" == *"get-contexts"* ]]; then '
    script += "printf 'CURRENT   NAME          CLUSTER   AUTHINFO\\n*         gke_a_r_one   c1        u1\\n          gke_a_r_two   c2        u2\\n'; exit 0; fi\n"
    script += "exit 0\n"
    (bindir / "kubectl").write_text(script)
    (bindir / "kubectl").chmod((bindir / "kubectl").stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.path.dirname(sys.executable)}")
    assert KubectlCLI(env={}).list_contexts() == ["gke_a_r_one", "gke_a_r_two"]
