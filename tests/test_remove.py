"""Remove this install: the reverse of the page's three stages as one press.
Gojira's own uninstall, from the fetched release whose terraform state made
the cluster, after what only the stack knows (the room's agent files in the
registry, its buckets); the script's --check as the verdict. Clean install,
clean delete (Shaz, 2026-12-19): the project holds nothing of it after."""

import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from stack import remove
from stack.clients import ToolError
from stack.model import Stack
from stack.runs import Runner
from stack.ui import make_app, run_words
from tests.fakes import FakeGcloud, FakeGitHub, FakeKubectl

EXAMPLES = Path(__file__).parent.parent / "examples"
VALUES = {"project": "p", "region": "us-central1", "cluster": "c", "org": ""}


def _wait(run, seconds=10):
    deadline = time.monotonic() + seconds
    while run.finished is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert run.finished is not None


def test_what_only_the_stack_knows_comes_from_the_rooms_template():
    stack = Stack.load(EXAMPLES / "stack-trial.yaml", VALUES)
    left = remove.leftovers(stack, VALUES, EXAMPLES)
    assert left.bundle_registry == "us-central1-docker.pkg.dev/p/apps/bundles"
    assert left.buckets == ["p-kobo-skills", "p-kobo-personas"]
    assert remove.packages_under(["us-central1-docker.pkg.dev/p/apps/bundles/onigiri", "us-central1-docker.pkg.dev/p/apps/kobo",
                                  "us-central1-docker.pkg.dev/p/apps/bundles-old/x"], left.bundle_registry) \
        == ["us-central1-docker.pkg.dev/p/apps/bundles/onigiri"]


def _state(root: Path, version: str, project: str, cluster: str) -> Path:
    d = root / version / "terraform"
    d.mkdir(parents=True)
    (d / "terraform.tfstate").write_text(json.dumps({"resources": [
        {"type": "google_container_cluster", "instances": [{"attributes": {"project": project, "name": cluster}}]}]}))
    (root / version / "scripts").mkdir()
    return root / version


def test_the_state_an_older_install_left_in_a_release_is_found_by_its_cluster(tmp_path):
    cache = tmp_path / "cache"
    _state(cache, "v1.10.2", "p", "old")           # older, the same project, a cluster torn down by hand
    _state(cache, "v1.10.3", "p", "c")             # the one that made it
    _state(cache, "v1.10.4", "other", "c")         # newer, another project's
    (cache / "v1.10.5").mkdir()                    # newest, no state at all
    assert remove.state_checkout(cache, "p", "c") == cache / "v1.10.3"
    # the same project's old state is not this install's: it was moved into a fresh profile once (2026-12-30)
    assert remove.state_checkout(cache, "p", "new") is None
    assert remove.state_holds(cache / "v1.10.2" / "terraform" / "terraform.tfstate", "p")
    assert remove.state_checkout(cache, "p", "elsewhere") is None
    (cache / "v1.10.3" / "terraform" / "terraform.tfstate").write_text("not json")
    assert remove.state_checkout(cache, "p", "c") is None


def test_terraform_state_lives_with_the_install_not_with_the_release(tmp_path):
    """The first real Remove press (2026-12-20) stopped before it began: the fetched
    release's terraform/ held the state of a cluster deleted by hand, so a new
    cluster of another name read as "replace" and install.sh refused. Two installs
    from one machine with one Gojira release shared one state. The state goes with
    the profile; the release's files are copied in each run; an older install's
    state is moved over once, and said."""
    cache = tmp_path / "cache"
    old = _state(cache, "v1.10.4", "p", "c")
    (old / "terraform" / "main.tf").write_text("# v1.10.4")
    (old / "terraform" / ".terraform.lock.hcl").write_text("lock")
    (old / "terraform" / "terraform.tfstate.backup").write_text("{}")
    profile_dir = tmp_path / "config" / "t"

    d, note = remove.terraform_dir(profile_dir, old, cache, "p", "c")
    assert d == profile_dir / "terraform" and (d / "main.tf").read_text() == "# v1.10.4"
    assert (d / ".terraform.lock.hcl").exists() and (d / "terraform.tfstate.backup").exists()
    assert remove.has_state_for(d, "p", "c") and not (old / "terraform" / "terraform.tfstate").exists()
    assert note.startswith("terraform's state for c moved from") and "stays with this install" in note

    new = _state(cache, "v1.10.5", "other", "x")               # a newer release, fetched later
    (new / "terraform" / "main.tf").write_text("# v1.10.5")
    d2, note2 = remove.terraform_dir(profile_dir, new, cache, "p", "c")
    assert d2 == d and (d / "main.tf").read_text() == "# v1.10.5"   # the newer files, the same state
    assert remove.has_state_for(d, "p", "c") and note2 == ""         # nothing to move: it is here already

    other = tmp_path / "config" / "u"                            # a second install on this machine
    d3, note3 = remove.terraform_dir(other, new, cache, "p", "elsewhere")
    assert d3 != d and not remove.has_state_for(d3, "p", "elsewhere") and note3 == ""


def _fake_uninstall(d: Path, *, rc: int = 0) -> None:
    (d / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "scripts" / "uninstall.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if [ -n \"${GOJIRA_ENV:-}\" ]; then set -a; source \"$GOJIRA_ENV\" 2>/dev/null || true; set +a; fi\n"
        "echo \"uninstall: args=$* PROJECT=$PROJECT TF_DIR=$TF_DIR\"\n"
        "case \" $* \" in *--check*) if [ -f \"$TF_DIR/left\" ]; then cat \"$TF_DIR/left\"; "
        "else echo \"  nothing of Gojira's in $PROJECT\"; fi; exit 0;; esac\n"
        # the purge: terraform's refusal when the test planted one (the state keeps what it could not
        # destroy), else a destroy that emptied the state, as the real one does
        "case \" $* \" in *--purge*) if [ -f \"$TF_DIR/tf-error\" ]; then cat \"$TF_DIR/tf-error\"; exit 1; fi; "
        "[ -f \"$TF_DIR/terraform.tfstate\" ] && echo '{\"version\": 4, \"resources\": []}' > \"$TF_DIR/terraform.tfstate\";; esac\n"
        "printf '\\033[1m== 1/6 connected apps\\033[0m\\n'; echo 'removing kobo'\n"
        f"[ {rc} != 0 ] && echo '  FAILED: gcloud artifacts docker images delete x failed: manifest is referenced by parent manifests'\n"
        f"exit {rc}\n")


def _site(tmp_path, monkeypatch, *, rc=0, state=True):
    monkeypatch.setenv("STACK_CACHE", str(tmp_path / "cache"))
    cache = tmp_path / "cache" / "gojira"              # where fetched releases live: $STACK_CACHE/gojira/<version>
    repo = _state(cache, "v1.10.4", "p", "c") if state else cache / "v1.10.4"
    _fake_uninstall(repo, rc=rc)
    (repo / "scripts" / "install.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    env = tmp_path / "gojira.env"
    env.write_text("PROJECT=p\nCLUSTER=c\nREGION=us-central1\n")
    (tmp_path / "kubeconfig").write_text("")
    k = FakeKubectl(ready={"gojira": (1, 1)})
    k.ns_set.add("gojira")
    k.configmaps[("gojira", "gojira-install")] = {"GOJIRA_VERSION": "v1.10.4"}
    gc = FakeGcloud(images=["us-central1-docker.pkg.dev/p/apps/bundles/onigiri", "us-central1-docker.pkg.dev/p/apps/kobo"],
                    buckets={"p-kobo-skills", "p-kobo-personas", "p-photos"})
    runner = Runner()
    app = make_app(tmp_path / "p.yaml", runner, perform=lambda *a, **kw: None, preflight=lambda s, t: [],
                   kubectl=lambda **kw: k, github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: gc,
                   latest=lambda: "v1.10.4")
    site = TestClient(app)
    site.post("/profiles", data={"name": "t", "stack_file": str(EXAMPLES / "stack-trial.yaml"), "env_file": str(env),
                                 "kubeconfig": str(tmp_path / "kubeconfig"), "gcp_project": "p", "region": "us-central1",
                                 "cluster": "c"})
    site.runner, site.gc, site.repo, site.env, site.k = runner, gc, repo, env, k
    return site


def test_the_page_offers_remove_only_with_something_there_and_asks_for_the_clusters_name(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    page = site.get("/p/t").text
    assert "<summary>Remove this install</summary>" in page and "Remove everything" in page
    assert "the 4 apps (litellm, cabal, liminal, kobo)" in page and "The project itself" in page
    assert page.index("<h2>History</h2>") < page.index("Remove this install") if "<h2>History</h2>" in page else True
    r = site.post("/p/t/remove", data={"confirm": "wrong"}, follow_redirects=False)
    assert r.status_code == 422 and "Type the cluster name, c, to confirm; nothing was removed." in r.text
    assert site.gc.deleted == [] and not site.runner.runs


def test_remove_deletes_what_the_stack_knows_then_runs_gojiras_uninstall_then_checks(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    r = site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/runs/1"
    run = site.runner.runs[1]
    _wait(run)
    assert run.status == "done", [ln.text for ln in run.lines]
    # the room's agent files and buckets, and nothing else in the registry or the project
    assert site.gc.deleted == ["image us-central1-docker.pkg.dev/p/apps/bundles/onigiri",
                               "bucket p-kobo-skills", "bucket p-kobo-personas"]
    assert "p-photos" in site.gc.buckets and "us-central1-docker.pkg.dev/p/apps/kobo" in site.gc.images
    texts = [ln.text for ln in run.lines]
    assert "deleted the agent files us-central1-docker.pkg.dev/p/apps/bundles/onigiri" in texts
    assert f"Gojira's uninstall, from {site.repo}" in texts
    tf_dir = site.env.parent / "terraform"
    assert f"uninstall: args=--purge --yes PROJECT=p TF_DIR={tf_dir}" in texts and f"uninstall: args=--check PROJECT=p TF_DIR={tf_dir}" in texts
    assert (tf_dir / "terraform.tfstate").exists() and any("moved from" in t and "stays with this install" in t for t in texts)
    assert "1/6 connected apps" in texts and "[1m" not in "".join(texts)      # the script's own headings, undressed
    purge, check = [i for i, t in enumerate(texts) if t.startswith("uninstall: args=--purge")][0], \
        [i for i, t in enumerate(texts) if t.startswith("uninstall: args=--check")][0]
    assert purge > texts.index("deleted the bucket p-kobo-personas") and check > purge
    assert "nothing of Gojira's in p" in texts                          # the --check sweep's own rows, as the verdict's lines
    w = run_words(run)
    assert (w.title, w.level, w.outcome) == ("t is removed", "ok", "Done in 0 s. p holds nothing of this install.")
    assert "Remove profile" in w.next_text and w.next_label == "Back to t"
    page = site.get("/runs/1").text
    assert "<h1 id=\"run-title\">t is removed" in page and 'class="details lines"' not in page


def test_the_sweep_is_the_verdict_even_when_the_script_exited_one(tmp_path, monkeypatch):
    """Shaz's press (2026-12-20): four image teardowns were refused by the registry,
    the purge deleted them minutes later, the sweep found nothing, and the script
    still exited 1, so the page said "stopped" over an empty project."""
    site = _site(tmp_path, monkeypatch, rc=1)
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert run.status == "done", [ln.text for ln in run.lines]
    assert any("args=--check" in ln.text for ln in run.lines)        # the sweep ran regardless
    warn = [ln.text for ln in run.lines if ln.level == "warn"]
    assert warn == ["Gojira's uninstall reported 1 failure on the way (its FAILED lines above) that a later step "
                    "finished; the sweep finds nothing left"]
    assert run_words(run).outcome.endswith("p holds nothing of this install.")


def test_what_the_sweep_finds_left_is_the_reason_the_run_stopped(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch, rc=1)
    (site.env.parent / "terraform").mkdir(exist_ok=True)
    (site.env.parent / "terraform" / "left").write_text("  left  cluster c\n  left  image repo apps\n")
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert run.status == "failed"
    assert "2 things of the install still in p: cluster c; image repo apps. Press Remove again" in run_words(run).outcome


def test_a_kept_line_after_a_purge_and_terraforms_leftovers_are_leftovers_and_the_run_says_why(tmp_path, monkeypatch):
    """Shaz's press (2026-12-30): terraform could not delete the database server's
    peering (Cloud SQL still counted the deleted instance as using it), so the
    script stopped before its purge step; the sweep listed the apps repo as kept
    and knew nothing of the peering or its range, and the page said "removed"
    over a project holding all three, and hid the Remove button."""
    site = _site(tmp_path, monkeypatch, rc=1)
    tf_dir = site.env.parent / "terraform"
    tf_dir.mkdir(exist_ok=True)
    (tf_dir / "left").write_text("  kept  image repo apps\n")
    (tf_dir / "tf-error").write_text("╷\n│ Error: Unable to remove Service Networking Connection, err: Producer services "
                                     "(e.g. CloudSQL, Cloud Memstore, etc.) are still using this connection.\n╵\n")
    (tf_dir / "terraform.tfstate").write_text(json.dumps({"resources": [
        {"mode": "data", "type": "google_compute_network", "name": "postgres", "instances": [{"attributes": {"project": "p"}}]},
        {"mode": "managed", "type": "google_compute_global_address", "name": "postgres",
         "instances": [{"index_key": 0, "attributes": {"project": "p", "name": "c-pg-1-range"}}]},
        {"mode": "managed", "type": "google_project_service", "name": "postgres",
         "instances": [{"index_key": "sqladmin.googleapis.com", "attributes": {"project": "p"}}]}]}))
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert run.status == "failed", [ln.text for ln in run.lines]
    outcome = run_words(run).outcome
    assert "2 things of the install still in p: image repo apps; 2 things terraform could not destroy " \
           "(google_compute_global_address.postgres[0], google_project_service.postgres[\"sqladmin.googleapis.com\"])" in outcome
    assert outcome.endswith("Press Remove again in a few minutes. The uninstall stopped at: Error: Unable to remove "
                            "Service Networking Connection, err: Producer services (e.g. CloudSQL, Cloud Memstore, etc.) "
                            "are still using this connection.")
    assert not any("sweep finds nothing left" in ln.text for ln in run.lines)
    # and the page still offers Remove: the state beside the env file holds the leftovers
    assert remove.has_state_for(tf_dir, "p", "c") and not remove.has_state_for(tf_dir, "other", "c")
    assert "<summary>Remove this install</summary>" in site.get("/p/t").text


def test_the_page_offers_remove_for_a_cluster_it_cannot_read_when_terraform_still_holds_something(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    site.k.namespaces = lambda: (_ for _ in ()).throw(ToolError("cluster gone"))   # the cluster is gone: nothing to read
    assert "<summary>Remove this install</summary>" not in site.get("/p/t").text   # nothing known to remove
    tf_dir = site.env.parent / "terraform"
    tf_dir.mkdir(exist_ok=True)
    (tf_dir / "terraform.tfstate").write_text(json.dumps({"resources": [
        {"mode": "managed", "type": "google_compute_forwarding_rule", "name": "postgres",
         "instances": [{"index_key": 0, "attributes": {"project": "p", "name": "c-pg-1-endpoint"}}]}]}))
    assert "<summary>Remove this install</summary>" in site.get("/p/t").text


def test_without_the_releases_state_the_run_says_the_cluster_may_be_left(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch, state=False)
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    warn = [ln.text for ln in run.lines if ln.level == "warn"]
    assert warn and "no terraform state on this machine names c in p" in warn[0] and "may be left" in warn[0]
    assert not any("--check" in ln.text and "TF_DIR=" not in ln.text for ln in run.lines)
    assert run.status == "done"


def test_the_words_for_a_remove_run():
    from stack.runs import Run
    going = Run(3, "stack-62", "remove", "shaz-brown-bear")
    assert run_words(going).title == "Removing stack-62"
    going.finished, going.ok = going.started + 540, True
    w = run_words(going)
    assert w.outcome == "Done in 9 min. shaz-brown-bear holds nothing of this install."
    assert w.next_text == "Next: on the stack-62 page, Remove profile forgets it on this machine too."
