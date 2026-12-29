"""One press for the whole file, to the end (install.md step 5): an app's
`setup:` command runs in its pod once the pods are ready (kobo's bootstrap
makes the org's repo, buckets and personas), the pod restarts when the file
says so, and the done page offers the `door:` the operator opens — a button
that port-forwards and sends the browser there, and the same command printed
for the terminal. Every test here fails at 0ff7f32 (no setup, no door, no
Open route)."""

import re
import socket
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from stack.clients import ToolError
from stack.model import App, Stack
from stack.profiles import Profile, Profiles
from stack.runs import Runner
from stack.steps import Clients, Door, Installer, Options, Report
from stack.ui import make_app
from tests.fakes import FakeGcloud, FakeGitHub, FakeGojira, FakeKubectl

ROOT = Path(__file__).parent.parent
KOBO = {"name": "kobo", "repo": "o/kobo", "setup": {"run": "python -m kobo_api.bootstrap", "restart": True},
        "door": "8090:80"}


def _stack(apps):
    return Stack.model_validate({"cluster": {"name": "c", "gcp_project": "p", "location": "us-central1"}, "apps": apps})


def _installer(tmp_path, stack, kubectl, *, github=None):
    lines = []
    o = Options(stack_dir=tmp_path, repo_root=tmp_path / "repos", poll_seconds=0, pr_wait_seconds=0.5,
                rollout_seconds=0.5, bootstrap_seconds=0.5, say=lines.append, merge_setup_prs=True)
    return Installer(stack, Clients(gojira=FakeGojira(), kubectl=kubectl, github=github or FakeGitHub()), o), lines


def _fresh_kubectl():
    """A namespace with no pods until the deploy is dispatched: a fresh install."""
    kubectl = FakeKubectl(ready={"kobo": (0, 0)})
    github = FakeGitHub(runs={"o/kobo": ("completed", "success")})
    real = github.dispatch

    def dispatch(repo, workflow):
        real(repo, workflow)
        kubectl.ready["kobo"] = (1, 1)
    github.dispatch = dispatch
    return kubectl, github


def test_a_fresh_install_runs_setup_in_the_pod_then_restarts_and_opens_a_door(tmp_path):
    kubectl, github = _fresh_kubectl()
    inst, lines = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    report = inst.install()
    i_exec = kubectl.calls.index("exec:kobo/kobo:python -m kobo_api.bootstrap")
    assert kubectl.calls.index("restart:kobo/kobo") > i_exec                 # restart after the command
    assert "kobo: setup ran (`python -m kobo_api.bootstrap`)" in report.done
    assert "kobo: restarted to read what setup made" in report.done
    assert any("org-config repo: done" in ln for ln in lines)               # what the command printed is shown
    assert report.doors == [Door("kobo", "kobo", 8090, 80)]
    assert report.doors[0].url == "http://localhost:8090"
    assert report.doors[0].command == "kubectl -n kobo port-forward svc/kobo 8090:80"
    assert any("open it at http://localhost:8090" in d for d in report.done)


def test_a_rerun_on_a_live_stack_skips_setup_but_a_named_app_runs_it_again(tmp_path):
    kubectl = FakeKubectl()                                                  # pods already up
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl)
    report = inst.install()
    assert not [c for c in kubectl.calls if c.startswith("exec:") or c.startswith("restart:")]
    assert "kobo: setup skipped (already running; name kobo to run it again)" in report.done
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl)
    inst.install(["kobo"])
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" in kubectl.calls and "restart:kobo/kobo" in kubectl.calls


def test_a_pod_left_not_ready_by_an_earlier_run_still_gets_its_setup(tmp_path):
    """A first run that failed after the deploy leaves a pod that is not ready;
    the rerun is not a rerun on a live stack — setup is still owed."""
    kubectl = FakeKubectl(ready={"kobo": (0, 1)})                            # a pod, not ready
    reads = []
    real = kubectl.pods_ready

    def pods_ready(ns):
        reads.append(ns)
        if len(reads) > 1:
            kubectl.ready["kobo"] = (1, 1)                                   # the pod comes up during the run
        return real(ns)
    kubectl.pods_ready = pods_ready
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=FakeGitHub(runs={"o/kobo": ("completed", "success")}))
    inst.install()
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" in kubectl.calls


def test_a_setup_command_that_fails_stops_the_run_with_its_last_lines(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_fail = "exit 1: org-config repo: failed: 403 from GitHub"
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    with pytest.raises(ToolError, match=r"kobo: `python -m kobo_api.bootstrap` failed: exit 1: .*403 from GitHub"):
        inst.install()
    assert "restart:kobo/kobo" not in kubectl.calls                          # nothing restarts after a failure


def test_setup_without_restart_leaves_the_pod_alone(tmp_path):
    kubectl, github = _fresh_kubectl()
    app = {**KOBO, "setup": {"run": "python -m kobo_api.bootstrap"}}
    inst, _ = _installer(tmp_path, _stack([app]), kubectl, github=github)
    inst.install()
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" in kubectl.calls
    assert "restart:kobo/kobo" not in kubectl.calls


def test_setup_waits_until_the_pod_is_handed_a_token_for_its_identity(tmp_path):
    """Run 41 (2026-12-21): kobo's bootstrap ran a second before IAM honoured
    its new Workload Identity binding; the bucket steps failed on the token
    and the page showed a 404 from the persona seed. The installer now asks
    the pod for a token first and runs setup only once one comes."""
    kubectl, github = _fresh_kubectl()
    kubectl.identity_script = ["token:403", "token:403", "token:200"]
    inst, lines = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    report = inst.install()
    probes = [i for i, c in enumerate(kubectl.calls) if c == "probe:kobo/kobo"]
    assert len(probes) == 3                                                  # refused twice, then a token
    assert probes[-1] < kubectl.calls.index("exec:kobo/kobo:python -m kobo_api.bootstrap")
    assert "kobo: setup ran (`python -m kobo_api.bootstrap`)" in report.done
    assert not any("took" in d and "cloud identity" in d for d in report.done)   # under 5 s: not worth a line


def test_the_wait_says_what_it_waits_on_and_the_note_says_how_long(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.identity_script = ["token:403", "token:200"]
    inst, lines = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    nows = []
    inst.o.now = nows.append
    import stack.steps as steps_module

    class Clock:                                   # seven seconds pass at every look; sleeping takes none
        t = 0.0

        def monotonic(self):
            Clock.t += 7.0
            return Clock.t

        def sleep(self, s):
            pass
    real = steps_module.time
    steps_module.time = Clock()
    try:
        report = inst.install()
    finally:
        steps_module.time = real
    assert any(n.startswith("kobo: waiting for its cloud identity to take effect (usually under a minute) (for ")
               for n in nows)
    assert any(re.fullmatch(r"kobo: its cloud identity took \d+ s to take effect", d) for d in report.done)


def test_an_identity_still_refused_at_the_deadline_stops_with_what_to_do(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.identity_script = ["token:403"]
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    inst.o.identity_wait_seconds = 0.2
    with pytest.raises(ToolError, match=r"kobo: the cluster still refuses it a token for its Google identity after "
                                       r"0 min\. Press Install again in a few minutes.*kobo/kobo is bound"):
        inst.install()
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" not in kubectl.calls   # setup never ran
    assert "restart:kobo/kobo" not in kubectl.calls


def test_a_pod_that_cannot_ask_for_a_token_is_not_waited_for(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.identity_script = ["probe:none"]
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    report = inst.install()
    assert kubectl.calls.count("probe:kobo/kobo") == 1
    assert "kobo: its image cannot check its cloud identity; running setup anyway" in report.done
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" in kubectl.calls
    kubectl, github = _fresh_kubectl()
    kubectl.identity_fail = "exit 126: exec failed"
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    report = inst.install()
    assert any(d.startswith("kobo: could not check its cloud identity (exit 126") for d in report.done)
    assert "exec:kobo/kobo:python -m kobo_api.bootstrap" in kubectl.calls


def test_the_probe_is_read_by_its_one_line():
    from stack.steps import read_identity_probe
    assert read_identity_probe("token:200\n") == "ok"
    assert read_identity_probe("Defaulted container \"kobo\"\ntoken:200\n") == "ok"   # kubectl's own line first
    assert read_identity_probe("token:403\n") == "waiting"
    assert read_identity_probe("token:000\n") == "waiting"                           # no metadata server answer
    assert read_identity_probe("") == "waiting"
    assert read_identity_probe("probe:none\n") == "none"


def test_a_door_is_local_and_service_port_and_an_empty_setup_is_refused():
    assert App.model_validate(KOBO).door_ports == (8090, 80)
    assert App.model_validate({"name": "a", "repo": "o/a"}).door_ports == (0, 0)
    with pytest.raises(ValueError, match="door"):
        App.model_validate({"name": "a", "repo": "o/a", "door": "8090"})
    for run in ("", "   "):                                                  # whitespace is no command either
        with pytest.raises(ValueError, match="setup.run must be a command"):
            App.model_validate({"name": "a", "repo": "o/a", "setup": {"run": run}})
    assert App.model_validate({"name": "a", "repo": "o/a", "door": "9:80"}).door_ports == (9, 80)


def test_the_stranger_file_bootstraps_the_room_and_opens_it():
    four = {"org": "myorg", "project": "my-proj", "region": "us-central1", "cluster": "gojira-sandbox"}
    kobo = next(a for a in Stack.load(ROOT / "examples" / "stack.yaml", four).apps if a.name == "kobo")
    assert kobo.setup is not None and kobo.setup.run == "python -m kobo_api.bootstrap" and kobo.setup.restart
    assert kobo.door_ports == (8090, 80)
    assert not any(a.setup or a.door for a in Stack.load(ROOT / "examples" / "stack.yaml", four).apps if a.name != "kobo")


# --- the page ------------------------------------------------------------------


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Forward:
    """Stands in for kubectl's port-forward: a listener on the local port."""

    def __init__(self, port):
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", port))
        self.sock.listen(1)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
                conn.close()
            except OSError:
                return

    def poll(self):
        return None


class _Dead:
    """A forward that exited at once (the port was taken, or no Service)."""

    def poll(self):
        return 1


def _site(tmp_path, port, forward=_Forward):
    stack_file = tmp_path / "stack.yaml"
    stack_file.write_text(f'''cluster: {{name: c, gcp_project: p, location: us-central1}}
apps:
  - name: kobo
    repo: tenishai/kobo
    setup: {{run: python -m kobo_api.bootstrap, restart: true}}
    door: "{port}:80"
''')
    book = Profiles()
    book.put(Profile(name="qa", stack_file=str(stack_file)))
    book.save(tmp_path / "profiles.yaml")
    forwards = []

    class Kubectl(FakeKubectl):
        def __init__(self):
            super().__init__()
            self.ns_set.update({"gojira", "kobo"})      # kobo is there and answers: its row offers Open

        def port_forward(self, ns, target, local, remote):
            forwards.append((ns, target, local, remote))
            return forward(local)

    def perform(target, action, apps, **_):
        return Report(done=["kobo: setup ran"], doors=[Door("kobo", "kobo", port, 80)])

    runner = Runner()
    site = TestClient(make_app(tmp_path / "profiles.yaml", runner, perform=perform, kubectl=lambda **kw: Kubectl(), github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: FakeGcloud()))
    site.forwards, site.runner = forwards, runner
    return site


def test_a_finished_install_offers_the_door_and_open_forwards_then_redirects(tmp_path):
    port = _free_port()
    site = _site(tmp_path, port)
    assert site.post("/p/qa/install", data={}, follow_redirects=False).status_code == 303
    run = site.runner.runs[1]
    deadline = time.monotonic() + 5
    while run.finished is None and time.monotonic() < deadline:
        time.sleep(0.02)
    page = site.get("/runs/1").text
    assert 'action="/p/qa/open/kobo"' in page and f"http://localhost:{port}" in page
    assert f"kubectl -n kobo port-forward svc/kobo {port}:80" in page       # the same by hand
    # the profile page offers it too, in the app's row once the cluster says it runs
    assert 'action="/p/qa/open/kobo"' in site.get("/p/qa/state/kobo").text
    r = site.post("/p/qa/open/kobo", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"http://localhost:{port}"
    assert site.forwards == [("kobo", "svc/kobo", port, 80)]
    site.post("/p/qa/open/kobo", follow_redirects=False)
    assert len(site.forwards) == 1                                          # a live forward is reused
    assert site.post("/p/qa/open/litellm", follow_redirects=False).status_code == 404


def test_a_forward_that_dies_is_a_stop_even_when_something_answers_on_the_port(tmp_path):
    """The local port is taken by something else: kubectl's forward exits at
    once, and whatever answers on the port is not the app."""
    port = _free_port()
    site = _site(tmp_path, port, forward=lambda local: _Dead())
    other = _Forward(port)                                                   # something else holds the port
    try:
        r = site.post("/p/qa/open/kobo", follow_redirects=False)
    finally:
        other.sock.close()
    assert r.status_code == 502 and "already in use" in r.text and f"svc/kobo {port}:80" in r.text
    r = site.post("/p/qa/open/kobo", follow_redirects=False)                 # a dead forward is not kept
    assert r.status_code == 502 and len(site.forwards) == 2


def test_a_door_that_will_not_open_is_a_sentence_with_the_command(tmp_path, monkeypatch):
    port = _free_port()
    site = _site(tmp_path, port)
    monkeypatch.setattr("stack.ui._port_answers", lambda p, seconds, proc=None: False)      # nothing ever answers
    r = site.post("/p/qa/open/kobo", follow_redirects=False)
    assert r.status_code == 502 and f"kubectl -n kobo port-forward svc/kobo {port}:80" in r.text
