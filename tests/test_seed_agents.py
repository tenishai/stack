"""`agents:` on an app (the room): after its setup, the install asks the room
for each agent through the room's own API from inside its pod, the way a
person would press Create, and waits for it to run. The install then ends
with someone to talk to. Every test here fails at 8d9fbe8 (no `agents:`)."""

import json
from pathlib import Path

import pytest

from stack import seed
from stack.clients import ToolError
from stack.model import App, SeedAgent, Stack
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeGitHub, FakeGojira, FakeKubectl

KOBO = {"name": "kobo", "repo": "o/kobo", "setup": {"run": "python -m kobo_api.bootstrap", "restart": True},
        "agents": [{"name": "onigiri", "persona": "helpful-generalist"}]}


def _stack(apps):
    return Stack.model_validate({"cluster": {"name": "c", "gcp_project": "p", "location": "us-central1"}, "apps": apps})


def _installer(tmp_path, stack, kubectl, *, github=None, named=()):
    lines = []
    o = Options(stack_dir=tmp_path, repo_root=tmp_path / "repos", poll_seconds=0, pr_wait_seconds=0.5,
                rollout_seconds=0.5, bootstrap_seconds=0.5, agent_wait_seconds=0.5, say=lines.append,
                merge_setup_prs=True)
    inst = Installer(stack, Clients(gojira=FakeGojira(), kubectl=kubectl, github=github or FakeGitHub()), o)
    return inst, lines


def _fresh_kubectl():
    kubectl = FakeKubectl(ready={"kobo": (0, 0)})
    github = FakeGitHub(runs={"o/kobo": ("completed", "success")})
    real = github.dispatch

    def dispatch(repo, workflow):
        real(repo, workflow)
        kubectl.ready["kobo"] = (1, 1)
    github.dispatch = dispatch
    return kubectl, github


def _answer(code, body):
    return json.dumps({"code": code, "body": body}) + "\n"


def _status(status, *steps):
    return _answer(200, {"name": "onigiri", "status": status,
                         "steps": [{"name": n, "label": label, "status": st, "error": err}
                                   for n, label, st, err in steps]})


SETUP_OUT = "org-config repo: skipped\npersonas: done\n"


def test_the_file_names_the_agents_the_room_makes():
    app = App.model_validate(KOBO)
    assert app.agents == [SeedAgent(name="onigiri", persona="helpful-generalist")]
    assert app.api_in_pod == "http://127.0.0.1:8080"
    with pytest.raises(ValueError):
        App.model_validate({**KOBO, "agents": [{"name": "Not A Label", "persona": "x"}]})
    with pytest.raises(ValueError):
        App.model_validate({**KOBO, "agents": [{"name": "onigiri"}]})          # a persona is the point


def test_a_fresh_install_asks_the_room_for_the_agent_and_waits_until_it_runs(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_script = [
        SETUP_OUT,
        _answer(201, {"name": "onigiri", "status": "pending"}),
        _status("provisioning", ("compose", "Compose the agent", "running", None)),
        _status("provisioning", ("compose", "Compose the agent", "done", None),
                ("onboard", "Deployment setup", "running", None)),
        _status("ready", ("compose", "Compose the agent", "done", None), ("onboard", "Deployment setup", "done", None),
                ("hello", "Says hello", "done", None)),
    ]
    inst, lines = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)

    report = inst.install()

    execs = [c for c in kubectl.calls if c.startswith("exec:kobo/kobo:")]
    assert execs[0].endswith("python -m kobo_api.bootstrap")
    create = execs[1]
    assert "create http://127.0.0.1:8080" in create and '"name": "onigiri"' in create \
        and '"persona": "helpful-generalist"' in create
    assert all("status http://127.0.0.1:8080 onigiri" in c for c in execs[2:]) and len(execs) == 5
    assert kubectl.calls.index("restart:kobo/kobo") < kubectl.calls.index(create)   # after setup's restart
    assert "kobo: the agent onigiri is up; talk to it in the room" in report.done
    assert [ln.strip() for ln in lines if ln.strip().startswith("onigiri:")] == [
        "onigiri: Compose the agent: working", "onigiri: Compose the agent: done",
        "onigiri: Deployment setup: working", "onigiri: Deployment setup: done", "onigiri: Says hello: done"]


def test_the_rooms_refusal_stops_the_run_in_its_own_words(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_script = [SETUP_OUT, _answer(422, {"error": "unknown persona: 'helpful-generalist'"})]
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    with pytest.raises(ToolError, match="kobo would not make the agent onigiri: unknown persona: 'helpful-generalist'"):
        inst.install()


def test_an_agent_that_fails_names_the_step_and_the_rooms_reason(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_script = [
        SETUP_OUT, _answer(201, {"name": "onigiri", "status": "pending"}),
        _status("failed", ("compose", "Compose the agent", "done", None),
                ("onboard", "Deployment setup", "failed", "gojira provisioning failed for app 9: failed steps: deploy")),
    ]
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    with pytest.raises(ToolError, match="the agent onigiri did not come up: Deployment setup: gojira provisioning failed"):
        inst.install()


def test_an_agent_the_room_already_has_is_left_alone_and_a_rerun_does_not_ask(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_script = [SETUP_OUT, _answer(409, {"error": "name taken: 'onigiri'", "code": "name_taken"})]
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    report = inst.install()
    assert "kobo: the agent onigiri is already there" in report.done
    assert len([c for c in kubectl.calls if "status http" in c]) == 0

    live = FakeKubectl()                                   # a rerun on a live stack: nothing asked
    inst, _ = _installer(tmp_path, _stack([KOBO]), live)
    report = inst.install()
    assert not any("create http" in c for c in live.calls)
    assert "kobo: its agents are kept as they are (name kobo to ask again)" in report.done


def test_a_slow_agent_is_a_stop_that_points_at_the_room(tmp_path):
    kubectl, github = _fresh_kubectl()
    kubectl.exec_script = [SETUP_OUT, _answer(201, {"name": "onigiri", "status": "pending"})]
    kubectl.exec_output = _status("provisioning", ("compose", "Compose the agent", "running", None))
    inst, _ = _installer(tmp_path, _stack([KOBO]), kubectl, github=github)
    with pytest.raises(ToolError, match=r"still being made after 0s \(Compose the agent\); see it in the room"):
        inst.install()


def test_the_in_pod_script_speaks_to_the_rooms_api(tmp_path):
    """The script the installer runs in the pod, run here against a tiny server:
    create posts the agent and status reads it, each answered as one JSON line."""
    import http.server
    import subprocess
    import sys
    import threading

    seen = []

    class Room(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            seen.append(("POST", self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"name": "onigiri", "status": "pending"}')

        def do_GET(self):
            seen.append(("GET", self.path, None))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"name": "onigiri", "status": "ready", "steps": []}')

    server = http.server.HTTPServer(("127.0.0.1", 0), Room)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        created = subprocess.run([sys.executable, *seed.create_command(base, SeedAgent(name="onigiri", persona="helpful-generalist"))[1:]],
                                 capture_output=True, text=True, check=True).stdout
        status = subprocess.run([sys.executable, *seed.status_command(base, "onigiri")[1:]],
                                capture_output=True, text=True, check=True).stdout
        refused = subprocess.run([sys.executable, *seed.status_command("http://127.0.0.1:1", "onigiri")[1:]],
                                 capture_output=True, text=True, check=True).stdout
    finally:
        server.shutdown()
    assert seen[0] == ("POST", "/api/agents", {"name": "onigiri", "persona": "helpful-generalist"})
    assert seen[1] == ("GET", "/api/agents/onigiri", None)
    assert not seed.read_create("onigiri", created).exists
    assert seed.read_status("onigiri", status).status == "ready"
    with pytest.raises(ValueError, match="could not say how the agent onigiri is doing \\(0\\)"):
        seed.read_status("onigiri", refused)                         # nothing listening: an answer, not a traceback


def test_the_trial_recipe_asks_the_room_for_the_sample_agent_and_the_room_hands_it_to_gojira():
    """The trial install ends with someone to talk to: the recipe names onigiri,
    and the room's settings send agents to Gojira (kobo 0.3.109+) with no mount
    override left over from before kobo#671."""
    import yaml
    examples = Path(__file__).parent.parent / "examples"
    stack = Stack.model_validate(yaml.safe_load((examples / "stack-trial.yaml").read_text()))
    kobo = next(a for a in stack.apps if a.name == "kobo")
    assert kobo.agents == [SeedAgent(name="onigiri", persona="helpful-generalist")]
    assert "secret_mounts" not in (kobo.contract or {})
    template = yaml.safe_load((examples / "stack" / "kobo-config.trial.template.yaml").read_text())
    assert template["delivery_backend"] == "gojira" and template["bundle_registry"]
