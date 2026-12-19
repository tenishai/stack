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


def test_the_uninstall_runs_from_the_release_whose_state_made_the_cluster(tmp_path):
    cache = tmp_path / "cache"
    _state(cache, "v1.10.3", "p", "c")             # the one that made it
    _state(cache, "v1.10.4", "other", "c")         # newer, another project's
    (cache / "v1.10.5").mkdir()                    # newest, no state at all
    assert remove.state_checkout(cache, "p", "c") == cache / "v1.10.3"
    assert remove.state_checkout(cache, "p", "elsewhere") is None
    (cache / "v1.10.3" / "terraform" / "terraform.tfstate").write_text("not json")
    assert remove.state_checkout(cache, "p", "c") is None


def _fake_uninstall(d: Path, *, rc: int = 0) -> None:
    (d / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "scripts" / "uninstall.sh").write_text(
        "#!/usr/bin/env bash\n"
        "if [ -n \"${GOJIRA_ENV:-}\" ]; then set -a; source \"$GOJIRA_ENV\" 2>/dev/null || true; set +a; fi\n"
        "echo \"uninstall: args=$* PROJECT=$PROJECT\"\n"
        "case \" $* \" in *--check*) echo '  kept  identity pool gojira'; exit 0;; esac\n"
        "printf '\\033[1m== 1/6 connected apps\\033[0m\\n'; echo 'removing kobo'\n"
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
    site.runner, site.gc, site.repo = runner, gc, repo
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
    assert "uninstall: args=--purge --yes PROJECT=p" in texts and "uninstall: args=--check PROJECT=p" in texts
    assert "1/6 connected apps" in texts and "[1m" not in "".join(texts)      # the script's own headings, undressed
    assert texts.index("uninstall: args=--purge --yes PROJECT=p") > texts.index("deleted the bucket p-kobo-personas")
    assert texts.index("uninstall: args=--check PROJECT=p") > texts.index("uninstall: args=--purge --yes PROJECT=p")
    assert "kept  identity pool gojira" in texts                        # the --check sweep's own rows, as the verdict's lines
    w = run_words(run)
    assert (w.title, w.level, w.outcome) == ("t is removed", "ok", "Done in 0 s. p holds nothing of this install.")
    assert "Remove profile" in w.next_text and w.next_label == "Back to t"
    page = site.get("/runs/1").text
    assert "<h1 id=\"run-title\">t is removed" in page and 'class="details lines"' not in page


def test_a_failed_uninstall_is_a_stop_that_points_at_its_last_red_line(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch, rc=1)
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert run.status == "failed"
    w = run_words(run)
    assert w.title == "Removing t stopped" and "Gojira's uninstall exited 1" in w.outcome
    assert not any("--check" in ln.text for ln in run.lines)        # no verdict on a run that stopped


def test_without_the_releases_state_the_run_says_the_cluster_may_be_left(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch, state=False)
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    warn = [ln.text for ln in run.lines if ln.level == "warn"]
    assert warn and "no terraform state on this machine names c in p" in warn[0] and "may be left" in warn[0]
    assert run.status == "done"


def test_the_words_for_a_remove_run():
    from stack.runs import Run
    going = Run(3, "stack-62", "remove", "shaz-brown-bear")
    assert run_words(going).title == "Removing stack-62"
    going.finished, going.ok = going.started + 540, True
    w = run_words(going)
    assert w.outcome == "Done in 9 min. shaz-brown-bear holds nothing of this install."
    assert w.next_text == "Next: on the stack-62 page, Remove profile forgets it on this machine too."
