"""The tool gateway: the one piece of an install that is not a Gojira app.

A stack file with a `tool_gateway:` block gets two images copied into its
registry by digest, helm charts in the order written, a folder of objects and
a wait, before the apps. A file without the block gets nothing new, and never
needs helm. The block used here is the one docs/install.md shows, so the
guide, the example files and the step cannot drift apart unseen.
"""

import os
import re
import shutil
import stat
import sys
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from stack import cli, clients, runs
from stack import preflight as pf
from stack.clients import HelmCLI, KubectlCLI, ToolError
from stack.model import Stack, reason
from stack.preflight import Check
from stack.runs import Runner, Target
from stack.steps import Clients, Installer, Options
from stack.ui import check_verdict, grouped_checks, make_app
from tests.fakes import FakeCrane, FakeGcloud, FakeGitHub, FakeGojira, FakeHelm, FakeKubectl
from tests.test_from_contract import _cabal, _crane
from tests.test_remove import _fake_uninstall, _state
from tests.test_steps import _upstream

ROOT = Path(__file__).parent.parent
EXAMPLES = ROOT / "examples"
CONTROLLER = "sha256:3020537a8a54041b7fdfe011e1510d24956056ca82788beb72e9e2643f465813"
PROXY = "sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695"
FROM_CONTROLLER = f"cr.agentgateway.dev/controller@{CONTROLLER}"
FROM_PROXY = f"cr.agentgateway.dev/agentgateway@{PROXY}"
VALUES = {"org": "acme", "project": "acme-agents", "region": "us-central1", "cluster": "gojira-sandbox"}
REGISTRY = "us-central1-docker.pkg.dev/acme-agents/apps"
SET = [x for k, v in VALUES.items() for x in ("--set", f"{k}={v}")]
CLUSTER = {"name": "c", "gcp_project": "p", "location": "us-central1"}
ONE_CHART = {"charts": [{"release": "gw", "chart": "oci://charts.example/gw", "version": "v1"}]}


def _block() -> str:
    """The block as the install guide shows it."""
    found = re.search(r"```yaml\n(tool_gateway:\n.*?)```", (ROOT / "docs" / "install.md").read_text(), re.S)
    assert found, "docs/install.md shows no tool_gateway: block"
    return found.group(1)


def _home(tmp_path, example="stack.yaml", block=True) -> Path:
    """An example stack file with the block added, and the example files it
    names copied beside it."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = tmp_path / "stack.yaml"
    path.write_text((EXAMPLES / example).read_text() + ("\n" + _block() if block else ""))
    shutil.copytree(EXAMPLES / "stack", tmp_path / "stack")
    return path


def _installer(stack, home, *, kubectl=None, crane=None, helm=None, gojira=None, values=None):
    lines: list[str] = []
    hands = Clients(gojira=gojira or FakeGojira(), kubectl=kubectl or FakeKubectl(), github=FakeGitHub(),
                    crane=crane, helm=helm)
    opts = Options(stack_dir=home, repo_root=home / "repos", poll_seconds=0, rollout_seconds=0.3,
                   say=lines.append, values=VALUES if values is None else values)
    return Installer(stack, hands, opts), lines


def _published(calls=None) -> FakeCrane:
    return FakeCrane(digests={FROM_CONTROLLER: CONTROLLER, FROM_PROXY: PROXY}, calls=calls)


def _by(checks, what):
    return next(c for c in checks if c.what == what)


def _wait(run, seconds=10):
    deadline = time.monotonic() + seconds
    while run.finished is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert run.finished is not None


# --- the block in the stack file -------------------------------------------------


def _load(gateway, apps=None):
    return Stack.model_validate({"cluster": CLUSTER, "apps": apps or [{"name": "kobo", "repo": "o/kobo"}],
                                 "tool_gateway": gateway})


def _why(gateway, apps=None) -> str:
    with pytest.raises(ValueError) as caught:
        _load(gateway, apps)
    return reason(caught.value)


def test_the_block_reads_as_the_guide_shows_it_and_before_the_four_values_are_filled():
    """The block is read from the file's raw text too, tokens unfilled (the
    trial recipe is read that way before a profile has its values)."""
    raw = yaml.safe_load((EXAMPLES / "stack-trial.yaml").read_text() + "\n" + _block())
    gw = Stack.model_validate(raw).tool_gateway
    assert gw is not None and gw.namespace == "agentgateway-system" and gw.wait_for == "tool-gateway"
    assert [(i.source, i.to, i.digest) for i in gw.images] == [
        (FROM_CONTROLLER, "agentgateway-controller:v1.8.1", CONTROLLER),
        (FROM_PROXY, "agentgateway:v1.8.1", PROXY)]
    assert [(c.release, c.version, c.values) for c in gw.charts] == [
        ("agentgateway-crds", "v1.8.1", ""), ("agentgateway", "v1.8.1", "stack/tool-gateway/values.yaml")]
    assert gw.objects == "stack/tool-gateway/objects"
    # the namespace has a default; only the charts are required
    assert _load(ONE_CHART).tool_gateway.namespace == "agentgateway-system"


def test_a_typo_or_a_loose_image_in_the_block_is_refused_with_one_sentence():
    digest = "sha256:" + "ab" * 32
    image = {"from": f"registry.example/gw@{digest}", "to": "gw:v1"}
    assert _why({**ONE_CHART, "image": []}) == ("tool_gateway has no key image; its keys are charts, images, "
                                                "namespace, objects, wait_for (at tool_gateway)")
    assert "tool_gateway.charts has no key value; its keys are chart, release, values, version" in \
        _why({"charts": [{**ONE_CHART["charts"][0], "value": "v.yaml"}]})
    assert "tool_gateway.images has no key tag" in _why({**ONE_CHART, "images": [{**image, "tag": "v1"}]})
    assert _why({"charts": []}).startswith("charts: names no chart")
    assert _why({"charts": [{"release": "gw", "chart": "oci://charts.example/gw"}]}) == \
        "Field required (at tool_gateway.charts.0.version)"
    # from: is by digest; to: is a name and a tag, with no registry and no digest
    assert "names no digest" in _why({**ONE_CHART, "images": [{**image, "from": "registry.example/gw:v1"}]})
    for to in ("registry.example/gw:v1", "gw", f"gw:v1@{digest}"):
        assert "must be a name and a tag" in _why({**ONE_CHART, "images": [{**image, "to": to}]})


def test_no_app_may_take_the_gateways_name():
    with pytest.raises(ValueError, match="an app may not be named tool-gateway"):
        Stack.model_validate({"cluster": CLUSTER, "apps": [{"name": "tool-gateway", "repo": "o/gw"}]})


# --- the step ----------------------------------------------------------------------


def test_the_example_block_installs_the_gateway_and_a_second_run_copies_nothing(tmp_path):
    path = _home(tmp_path)
    stack = Stack.load(path, VALUES)
    kubectl, gojira = FakeKubectl(ready={"tool-gateway": (2, 2)}), FakeGojira()
    crane, helm = _published(kubectl.calls), FakeHelm(kubectl.calls)       # one list: the order across the three
    inst, lines = _installer(stack, tmp_path, kubectl=kubectl, crane=crane, helm=helm, gojira=gojira)
    report = inst.install(["tool-gateway"])

    folder = str(tmp_path / "stack" / "tool-gateway" / "objects")
    assert kubectl.calls == [
        f"crane copy:{FROM_CONTROLLER}:{REGISTRY}/agentgateway-controller:v1.8.1",
        f"crane copy:{FROM_PROXY}:{REGISTRY}/agentgateway:v1.8.1",
        "helm upgrade:agentgateway-crds:oci://cr.agentgateway.dev/charts/agentgateway-crds:v1.8.1:"
        "agentgateway-system:no values",
        "helm upgrade:agentgateway:oci://cr.agentgateway.dev/charts/agentgateway:v1.8.1:agentgateway-system:values",
        f"apply:{folder}",
    ]
    # the copies are the bytes the file names
    assert crane.digests[f"{REGISTRY}/agentgateway-controller:v1.8.1"] == CONTROLLER
    assert crane.digests[f"{REGISTRY}/agentgateway:v1.8.1"] == PROXY
    # the controller chart got the values file with the registry filled in, and the file is gone after
    text = helm.values_seen["agentgateway"]
    assert "{" not in text and yaml.safe_load(text) == {
        "image": {"registry": REGISTRY},
        "controller": {"image": {"repository": "agentgateway-controller", "tag": f"v1.8.1@{CONTROLLER}"}},
        "proxy": {"image": {"repository": "agentgateway", "tag": f"v1.8.1@{PROXY}"}}}
    assert not Path(helm.values_paths["agentgateway"]).exists()
    # the wait is on the namespace the block names, and the step is said under its own heading
    assert "tool gateway: 2/2 pods ready" in report.done
    assert [ln for ln in lines if ln.startswith("== ")] == ["== cluster", "== tool gateway"]
    assert "  tool gateway: applied stack/tool-gateway/objects (3 objects)" in lines
    assert gojira.calls == ["register:gojira-sandbox"]                     # no app was touched
    assert not any(REGISTRY in ln for ln in lines)                         # nothing from the values file is said

    kubectl.calls.clear()
    inst, _ = _installer(stack, tmp_path, kubectl=kubectl, crane=crane, helm=helm, gojira=gojira)
    again = inst.install(["tool-gateway"])
    assert len(crane.copied) == 2                                          # the two from the first run, no more
    assert [c.split(":")[0] for c in kubectl.calls] == ["helm upgrade", "helm upgrade", "apply"]
    assert f"tool gateway: agentgateway:v1.8.1 is in the install registry ({PROXY[:19]}…)" in again.done


def test_the_gateway_goes_in_after_the_cluster_and_before_the_apps_or_alone_by_name(tmp_path):
    _upstream(tmp_path)
    stack = _load(ONE_CHART, [_cabal()])
    helm = FakeHelm()

    def heads(names):
        inst, lines = _installer(stack, tmp_path, crane=_crane(), helm=helm)
        inst.install(names)
        return [ln for ln in lines if ln.startswith("== ")]

    assert heads([]) == ["== cluster", "== tool gateway", "== cabal"]
    assert heads(["cabal"]) == ["== cluster", "== cabal"]                  # a named app leaves the gateway alone
    assert heads(["tool-gateway"]) == ["== cluster", "== tool gateway"]
    assert heads(["cabal", "tool-gateway"]) == ["== cluster", "== tool gateway", "== cabal"]
    assert len(helm.calls) == 3
    inst, _ = _installer(stack, tmp_path, crane=_crane(), helm=helm)
    with pytest.raises(ToolError, match="not in the stack file: nope"):
        inst.install(["tool-gateway", "nope"])


def test_a_copy_that_lands_other_bytes_stops_before_any_chart(tmp_path):
    class Moved(FakeCrane):
        def copy(self, src, dst):
            super().copy(src, dst)
            self.digests[dst] = "sha256:" + "0" * 64

    stack = Stack.load(_home(tmp_path), VALUES)
    helm = FakeHelm()
    inst, _ = _installer(stack, tmp_path, crane=Moved(digests={FROM_CONTROLLER: CONTROLLER}), helm=helm)
    with pytest.raises(ToolError, match=r"agentgateway-controller:v1.8.1 holds sha256:000000000000… after the copy, "
                                        r"and the stack file names sha256:3020537a8a54…"):
        inst.install_tool_gateway()
    assert helm.calls == []


def test_what_stops_the_step_is_said_in_a_sentence(tmp_path):
    stack = Stack.load(_home(tmp_path), VALUES)
    # a value the values file needs and the run does not have: the same sentence a template gets
    helm = FakeHelm()
    inst, _ = _installer(stack, tmp_path, crane=_published(), helm=helm, values={"project": "acme-agents"})
    with pytest.raises(ToolError, match=r"tool gateway: stack/tool-gateway/values.yaml: needs values for \{region\}: "
                                        "set org, project, region and cluster on the profile"):
        inst.install_tool_gateway()
    assert [c.split(":")[1] for c in helm.calls] == ["agentgateway-crds"]   # the chart with no values went in
    # the gateway never comes up: the wait ends, and says what it saw
    inst, _ = _installer(stack, tmp_path, kubectl=FakeKubectl(ready={"tool-gateway": (0, 1)}), crane=_published(),
                         helm=FakeHelm())
    with pytest.raises(ToolError, match="tool gateway: 0/1 pods ready after"):
        inst.install_tool_gateway()
    # helm says no: its sentence, with the chart's name
    refused = FakeHelm()
    refused.fail = "helm upgrade --install failed: context deadline exceeded"
    inst, _ = _installer(stack, tmp_path, crane=_published(), helm=refused)
    with pytest.raises(ToolError, match="tool gateway: chart agentgateway-crds: helm upgrade --install failed"):
        inst.install_tool_gateway()
    # no helm at all
    inst, _ = _installer(stack, tmp_path, crane=_published())
    with pytest.raises(ToolError, match="its charts are installed with helm, and none is configured"):
        inst.install_tool_gateway()


def test_without_wait_for_or_objects_the_step_ends_at_the_charts():
    kubectl, helm = FakeKubectl(ready={"tool-gateway": (0, 1)}), FakeHelm()
    inst, _ = _installer(_load(ONE_CHART), Path("/nowhere"), kubectl=kubectl, helm=helm)
    inst.install_tool_gateway()
    assert helm.calls == ["helm upgrade:gw:oci://charts.example/gw:v1:agentgateway-system:no values"]
    assert kubectl.calls == [] and kubectl.applied == []
    assert inst.report.done == ["tool gateway: chart gw v1 is installed in agentgateway-system"]


# --- a file without the block --------------------------------------------------------


def _fake_hands(monkeypatch, kubectl, helm_made):
    """`perform` with fakes for every hand it opens; `helm_made` collects how helm was built."""
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.setattr(runs, "open_gojira", lambda stack, target, say=print: (kubectl, FakeGojira()))
    monkeypatch.setattr(runs, "github_for", lambda stack, env=None: FakeGitHub())
    monkeypatch.setattr(runs, "CraneCLI", lambda env=None: _published(kubectl.calls))

    def helm_cli(context="", env=None):
        helm_made.append(context)
        return FakeHelm(kubectl.calls)
    monkeypatch.setattr(runs, "HelmCLI", helm_cli)


def test_a_file_without_the_block_changes_nothing_and_never_asks_for_helm(tmp_path, monkeypatch):
    stack = Stack.load(EXAMPLES / "stack.yaml", VALUES)
    target = Target(stack_file=EXAMPLES / "stack.yaml", values=VALUES)
    assert stack.tool_gateway is None
    tools = pf.check_tools(stack, target, which=lambda tool: f"/usr/bin/{tool}")
    assert [c.what for c in tools] == ["kubectl", "gh", "crane"]
    rows = pf.check_files(stack, target) + pf.check_tool_gateway_settings(stack, target) \
        + pf.check_gateway_api(stack, FakeKubectl())
    assert not [c for c in rows if c.what.startswith("tool gateway")]
    # a run: no heading, no folder applied, and no helm built
    _upstream(tmp_path)
    plain = Stack.model_validate({"cluster": CLUSTER, "apps": [_cabal()]})
    kubectl = FakeKubectl()
    inst, lines = _installer(plain, tmp_path, kubectl=kubectl, crane=_crane())
    inst.install()
    assert [ln for ln in lines if ln.startswith("== ")] == ["== cluster", "== cabal"]
    assert not [c for c in kubectl.calls if c.startswith("apply:")]
    made: list[str] = []
    _fake_hands(monkeypatch, FakeKubectl(), made)
    monkeypatch.setattr(Installer, "install", lambda self, names=None: self.report)
    runs.perform(Target(stack_file=_home(tmp_path / "plain", block=False), values=VALUES), "install", [],
                 say=lambda line: None)
    assert made == []


def test_the_command_line_installs_the_gateway_alone_on_the_installs_context(tmp_path, monkeypatch, capsys):
    path = _home(tmp_path)
    kubectl, made = FakeKubectl(), []
    _fake_hands(monkeypatch, kubectl, made)
    assert cli.main(["install", str(path), "tool-gateway", *SET]) == 0
    assert made == ["gke_acme-agents_us-central1_gojira-sandbox"]          # the stack file's kube_context, not the shell's
    assert [c.split(":")[0] for c in kubectl.calls] == ["crane copy", "crane copy", "helm upgrade", "helm upgrade",
                                                        "apply"]
    assert "== tool gateway" in capsys.readouterr().out
    # a run that names only an app builds no helm: the gateway is not its business
    monkeypatch.setattr(Installer, "install", lambda self, names=None: self.report)
    assert cli.main(["install", str(path), "kobo", *SET]) == 0 and len(made) == 1


def test_naming_the_gateway_where_it_cannot_go_is_a_sentence_before_anything_is_opened(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("PYTHONPATH", raising=False)

    def never(*a, **kw):
        raise AssertionError("nothing is opened for a refusal")
    monkeypatch.setattr(runs, "open_gojira", never)
    with_block, without = _home(tmp_path / "a"), _home(tmp_path / "b", block=False)
    for argv, sentence in (
        (["upgrade", str(with_block), "tool-gateway"],
         "stopped: tool-gateway is not upgraded with `stack upgrade`: change the versions in the tool_gateway: "
         "block, then run `stack install <file> tool-gateway`"),
        (["config", str(with_block), "tool-gateway"],
         "stopped: tool-gateway has no config file to write again: change the tool_gateway: block or its values "
         "file, then run `stack install <file> tool-gateway`"),
        (["install", str(without), "tool-gateway"],
         "stopped: the stack file has no tool_gateway: block, so there is no tool-gateway to install"),
        (["upgrade", str(without), "tool-gateway"],
         "stopped: the stack file has no tool_gateway: block, so there is no tool-gateway to upgrade"),
    ):
        assert cli.main([*argv, *SET]) == 1
        err = capsys.readouterr().err
        assert err.strip() == sentence and "Traceback" not in err
    # the steps say the same when asked directly
    inst, _ = _installer(_load(ONE_CHART), tmp_path, helm=FakeHelm())
    with pytest.raises(ToolError, match="is not upgraded with `stack upgrade`"):
        inst.upgrade(["tool-gateway"])
    with pytest.raises(ToolError, match="has no config file to write again"):
        inst.config(["tool-gateway"])


# --- the two hands -------------------------------------------------------------------


def test_helm_names_the_installs_context_on_every_call_and_waits_ten_minutes(monkeypatch):
    seen = []

    def fake_run(args, *, stdin=None, check=True, timeout=120, env=None):
        seen.append((args, timeout, env))
        return ""
    monkeypatch.setattr(clients, "_run", fake_run)
    monkeypatch.setattr(clients.shutil, "which", lambda name: f"/usr/bin/{name}")
    helm = HelmCLI("the-installs-context", env={"KUBECONFIG": "/the/profiles"})
    helm.upgrade_install("agentgateway-crds", "oci://charts.example/crds", "v1.8.1", "agentgateway-system")
    helm.upgrade_install("agentgateway", "oci://charts.example/gw", "v1.8.1", "agentgateway-system", "/tmp/v.yaml")
    assert seen[0][0] == ["helm", "--kube-context", "the-installs-context", "upgrade", "--install",
                          "agentgateway-crds", "oci://charts.example/crds", "--version", "v1.8.1",
                          "-n", "agentgateway-system", "--create-namespace", "--wait", "--timeout", "10m0s"]
    assert seen[1][0][12:] == ["-f", "/tmp/v.yaml", "--wait", "--timeout", "10m0s"]
    # the wrapper outlasts the ten minutes helm is given, in the profile's environment
    assert all(timeout >= 600 and env["KUBECONFIG"] == "/the/profiles" for _, timeout, env in seen)


def _tool(bindir: Path, name: str, body: str) -> None:
    bindir.mkdir(exist_ok=True)
    f = bindir / name
    f.write_text("#!/usr/bin/env bash\n" + body)
    f.chmod(f.stat().st_mode | stat.S_IEXEC)


def test_helm_uninstall_of_a_release_that_is_not_there_is_fine_and_a_real_no_is_not(tmp_path, monkeypatch):
    seen = tmp_path / "seen"
    _tool(tmp_path / "bin", "helm", f'echo "$* KUBECONFIG=$KUBECONFIG" >> {seen}\n'
          'case "$*" in\n'
          '  *"uninstall gone"*) echo "Error: uninstall: Release not loaded: gone: release: not found" >&2; exit 1;;\n'
          '  *"uninstall stuck"*) echo "Error: Kubernetes cluster unreachable" >&2; exit 1;;\n'
          'esac\nexit 0\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.path.dirname(sys.executable)}:/usr/bin:/bin")
    helm = HelmCLI("ctx", env={"KUBECONFIG": "/the/profiles"})
    assert helm.uninstall("agentgateway", "agentgateway-system") is True
    assert helm.uninstall("gone", "agentgateway-system") is False
    with pytest.raises(ToolError, match="helm uninstall stuck failed: Error: Kubernetes cluster unreachable"):
        helm.uninstall("stuck", "agentgateway-system")
    assert seen.read_text().splitlines()[0] == \
        "--kube-context ctx uninstall agentgateway -n agentgateway-system KUBECONFIG=/the/profiles"
    monkeypatch.setenv("PATH", f"{tmp_path / 'empty'}")
    with pytest.raises(ToolError, match="helm is not on PATH"):
        HelmCLI("ctx")


def test_kubectl_applies_and_deletes_a_folder_and_asks_for_a_kind_on_the_installs_context(tmp_path, monkeypatch):
    seen = tmp_path / "seen"
    _tool(tmp_path / "bin", "kubectl", f'echo "$*" >> {seen}\ncase "$*" in *"get crd absent"*) exit 1;; esac\nexit 0\n')
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.path.dirname(sys.executable)}:/usr/bin:/bin")
    kubectl = KubectlCLI("ctx", env={})
    kubectl.apply_file("/the/objects")
    kubectl.delete_file("/the/objects")
    assert kubectl.crd_exists("gateways.gateway.networking.k8s.io") and not kubectl.crd_exists("absent")
    assert seen.read_text().splitlines() == [
        "--context ctx --request-timeout=20s apply -f /the/objects",
        "--context ctx --request-timeout=20s delete -f /the/objects --ignore-not-found --timeout=120s",
        "--context ctx --request-timeout=20s get crd gateways.gateway.networking.k8s.io",
        "--context ctx --request-timeout=20s get crd absent",
    ]


# --- Check -----------------------------------------------------------------------------


def test_check_asks_for_helm_and_for_the_blocks_files(tmp_path):
    path = _home(tmp_path)
    stack, target = Stack.load(path, VALUES), Target(stack_file=path, values=VALUES)
    tools = pf.check_tools(stack, target, which=lambda tool: None if tool == "helm" else f"/usr/bin/{tool}")
    assert [c.what for c in tools] == ["kubectl", "gh", "crane", "helm"]
    assert _by(tools, "helm").status == "fail" and "brew install helm" in _by(tools, "helm").detail
    values, objects = "tool gateway: values stack/tool-gateway/values.yaml", "tool gateway: objects stack/tool-gateway/objects"
    rows = pf.check_files(stack, target)
    assert _by(rows, values).status == "ok"
    assert _by(rows, objects).detail == "3 files: 00-namespaces.yaml, 10-gateway.yaml, 20-room-access.yaml"
    # a folder with nothing to apply, then no folder, and no values file: each a stop, said here first
    folder = tmp_path / "stack" / "tool-gateway" / "objects"
    for f in folder.iterdir():
        f.unlink()
    assert "holds no .yaml file" in _by(pf.check_files(stack, target), objects).detail
    folder.rmdir()
    (tmp_path / "stack" / "tool-gateway" / "values.yaml").unlink()
    rows = pf.check_files(stack, target)
    assert _by(rows, objects).status == "fail" and _by(rows, objects).detail == f"no such folder: {folder}"
    assert _by(rows, values).status == "fail" and "no such file" in _by(rows, values).detail


def test_the_stack_file_and_the_config_must_agree_about_the_gateway(tmp_path):
    (tmp_path / "kobo.tmpl").write_text("api_base_url: http://kobo\n")
    apps = [{"name": "kobo", "repo": "o/kobo", "secrets": {"kobo-config": {"config.yaml": "template:kobo.tmpl"}}}]
    target = Target(stack_file=tmp_path / "stack.yaml", values=VALUES)
    with_block, without = _load(ONE_CHART, apps), Stack.model_validate({"cluster": CLUSTER, "apps": apps})
    assert pf.check_tool_gateway_settings(without, target) == []
    row = _by(pf.check_tool_gateway_settings(with_block, target), "tool gateway: settings")
    assert row.status == "warn" and "nothing is told to use it yet" in row.detail
    (tmp_path / "kobo.tmpl").write_text("agentgateway_url: http://tools.tool-gateway.svc.cluster.local:8080/mcp\n")
    row = _by(pf.check_tool_gateway_settings(with_block, target), "tool gateway: settings")
    assert row.status == "ok" and row.detail == "kobo's config points at it (agentgateway_url)"
    # the one row a file without the block can get
    row = _by(pf.check_tool_gateway_settings(without, target), "tool gateway: settings")
    assert row.status == "fail"
    assert row.detail.startswith("kobo's config names a tool gateway (agentgateway_url) that the stack file does "
                                 "not install")
    (tmp_path / "kobo.tmpl").write_text('agentgateway_url: ""\n')              # set to nothing is not set
    assert pf.check_tool_gateway_settings(without, target) == []


def test_the_whole_check_files_the_gateways_rows_under_their_own_heading(tmp_path, monkeypatch):
    path = _home(tmp_path)
    stack, target = Stack.load(path, VALUES), Target(stack_file=path, values=VALUES)
    kubectl = FakeKubectl()
    kubectl.ns_set.add("gojira")
    monkeypatch.setattr(pf, "KubectlCLI", lambda context="", env=None: kubectl)
    monkeypatch.setattr(pf, "open_gojira", lambda stack, target, say=print: (kubectl, FakeGojira()))
    monkeypatch.setattr(pf, "github_for", lambda stack, env=None: FakeGitHub())
    apps = [a.name for a in stack.apps]

    checks = pf.preflight(stack, target, which=lambda tool: f"/usr/bin/{tool}")
    api = _by(checks, "tool gateway: Gateway API")
    assert api.status == "fail" and api.detail == ("this cluster does not serve the Gateway API kinds the tool "
                                                   "gateway needs; a managed Autopilot cluster has them")
    assert check_verdict(checks, "t") == ("fail", "1 thing is missing (in red above). Fix it, then run the check again.")

    kubectl.crds.add("gateways.gateway.networking.k8s.io")
    checks = pf.preflight(stack, target, which=lambda tool: f"/usr/bin/{tool}")
    groups = grouped_checks(checks, apps)
    assert [h for h, _ in groups][:4] == ["On this machine", "GitHub", "The cluster", "The tool gateway"]
    assert [c.what for c in dict(groups)["The tool gateway"]] == [
        "tool gateway: values stack/tool-gateway/values.yaml", "tool gateway: objects stack/tool-gateway/objects",
        "tool gateway: settings", "tool gateway: Gateway API"]
    assert "helm" in [c.what for c in dict(groups)["On this machine"]]
    # the example template sets no gateway yet: an amber row, and the verdict is still the next thing to do
    assert _by(checks, "tool gateway: settings").status == "warn"
    assert check_verdict(checks, "t") == ("ok", "Nothing is missing. Next: press Install on the t page.")
    # with every app up, the amber row is one thing to look at and nothing more
    done = [Check("Gojira", "ok", "context c"), Check("kobo: Gojira", "ok", "active"),
            _by(checks, "tool gateway: settings"), api]
    assert check_verdict(done, "t")[0] == "fail"
    assert check_verdict(done[:3], "t") == ("warn", "Everything is installed. 1 thing to look at (in amber above).")


# --- Remove, and the Check page -------------------------------------------------------


def _site(tmp_path, monkeypatch, *, block=True, checks=None):
    """A profile on the trial recipe (with the block), a fetched Gojira whose
    uninstall is a script that says what it was asked, and fakes for the hands."""
    monkeypatch.setenv("STACK_CACHE", str(tmp_path / "cache"))
    repo = _state(tmp_path / "cache" / "gojira", "v1.10.4", "p", "c")
    _fake_uninstall(repo)
    (repo / "scripts" / "install.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    env = tmp_path / "gojira.env"
    env.write_text("PROJECT=p\nCLUSTER=c\nREGION=us-central1\n")
    (tmp_path / "kubeconfig").write_text("")
    kubectl = FakeKubectl(ready={"gojira": (1, 1)})
    kubectl.ns_set.add("gojira")
    kubectl.configmaps[("gojira", "gojira-install")] = {"GOJIRA_VERSION": "v1.10.4"}
    helm = FakeHelm(kubectl.calls)
    made: list[dict] = []

    def helm_cli(**kw):
        made.append(kw)
        return helm
    runner = Runner()
    app = make_app(tmp_path / "p.yaml", runner, perform=lambda *a, **kw: None, preflight=lambda s, t: checks or [],
                   kubectl=lambda **kw: kubectl, github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: FakeGcloud(),
                   helm=helm_cli, latest=lambda: "v1.10.4")
    site = TestClient(app)
    home = tmp_path / "install"
    home.mkdir()
    site.post("/profiles", data={"name": "t", "stack_file": str(_home(home, "stack-trial.yaml", block)),
                                 "env_file": str(env), "kubeconfig": str(tmp_path / "kubeconfig"),
                                 "gcp_project": "p", "region": "us-central1", "cluster": "c"})
    site.runner, site.kubectl, site.helm, site.helm_made, site.home = runner, kubectl, helm, made, home
    return site


def test_the_check_page_shows_the_gateways_rows_under_the_tool_gateway(tmp_path, monkeypatch):
    rows = [Check("helm", "ok", "/usr/bin/helm"),
            Check("tool gateway: Gateway API", "ok", "the cluster serves the Gateway API kinds"),
            Check("kobo: Gojira", "warn", "not connected; Install does it")]
    site = _site(tmp_path, monkeypatch, checks=rows)
    site.post("/p/t/check", follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    texts = [ln.text for ln in run.lines]
    assert [ln.text for ln in run.lines if ln.level == "head"] == ["On this machine", "The tool gateway", "kobo"]
    row = next(i for i, t in enumerate(texts) if t.startswith("tool gateway: Gateway API"))
    assert texts.index("The tool gateway") < row < texts.index("kobo")
    page = site.get("/runs/1").text
    assert "The tool gateway" in page and page.index("On this machine") < page.index("The tool gateway")


def _removed(site):
    site.kubectl.calls.clear()
    r = site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    assert r.status_code == 303
    run = site.runner.runs[1]
    _wait(run)
    return run, [ln.text for ln in run.lines]


def test_remove_takes_the_gateway_out_before_gojiras_uninstall_runs(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    site.helm.releases[("agentgateway-system", "agentgateway")] = {}       # the CRD release is already gone
    run, texts = _removed(site)
    assert run.status == "done", texts
    folder = site.home / "stack" / "tool-gateway" / "objects"
    # the objects first, then the releases, last installed first; a release that is not there is fine
    assert site.kubectl.calls == [f"delete:{folder}", "helm uninstall:agentgateway:agentgateway-system",
                                  "helm uninstall:agentgateway-crds:agentgateway-system"]
    assert site.helm_made == [{"context": "gke_p_us-central1_c", "env": site.helm_made[0]["env"]}]
    said = ["deleted the tool gateway's objects (stack/tool-gateway/objects)",
            "removed the chart agentgateway from agentgateway-system",
            "no chart agentgateway-crds in agentgateway-system"]
    at = [texts.index(line) for line in said]
    uninstall = next(i for i, t in enumerate(texts) if t.startswith("uninstall: args=--purge"))
    assert texts.index("what only the stack knows") < at[0] < at[1] < at[2] < uninstall


def test_a_cluster_that_does_not_answer_is_one_line_and_the_remove_goes_on(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    site.kubectl.unreachable = True
    run, texts = _removed(site)
    assert run.status == "done", texts
    assert site.kubectl.calls == [] and site.helm_made == []
    assert [t for t in texts if "tool gateway" in t] == [
        "the cluster does not answer, so the tool gateway is left to be removed with the cluster"]
    assert any(t.startswith("uninstall: args=--purge") for t in texts)      # the rest of the remove ran
    assert any(t.startswith("uninstall: args=--check") for t in texts)


def test_helm_saying_no_on_the_way_out_is_a_line_too_and_no_block_means_no_helm(tmp_path, monkeypatch):
    site = _site(tmp_path / "a", monkeypatch)
    site.helm.fail = "helm uninstall agentgateway failed: Error: timed out\nmore"
    run, texts = _removed(site)
    assert run.status == "done", texts
    assert "the chart agentgateway was not removed: helm uninstall agentgateway failed: Error: timed out" in texts
    plain = _site(tmp_path / "b", monkeypatch, block=False)
    run, texts = _removed(plain)
    assert run.status == "done" and plain.helm_made == [] and plain.kubectl.calls == []
    assert not [t for t in texts if "tool gateway" in t or "chart" in t]


# --- the example files -------------------------------------------------------------------


def test_the_example_objects_are_the_ones_the_gateway_needs():
    folder = EXAMPLES / "stack" / "tool-gateway" / "objects"
    assert sorted(f.name for f in folder.iterdir()) == ["00-namespaces.yaml", "10-gateway.yaml", "20-room-access.yaml"]
    docs = {f.name: [d for d in yaml.safe_load_all(f.read_text()) if d] for f in folder.iterdir()}
    named = {name: [(d["kind"], d["metadata"].get("namespace", ""), d["metadata"]["name"]) for d in ds]
             for name, ds in docs.items()}
    assert named == {
        "00-namespaces.yaml": [("Namespace", "", "tool-gateway"), ("Namespace", "", "kobo-tools")],
        "10-gateway.yaml": [("AgentgatewayParameters", "tool-gateway", "tools"), ("Gateway", "tool-gateway", "tools")],
        "20-room-access.yaml": [("Role", "kobo-tools", "kobo-tool-gateway"),
                                ("RoleBinding", "kobo-tools", "kobo-tool-gateway")],
    }
    spaces, (params, gateway), (role, binding) = (docs[n] for n in sorted(docs))
    # the label on the room's namespace is the one the listener admits routes by
    assert spaces[1]["metadata"]["labels"]["tools-gateway"] == "allowed"
    assert gateway["spec"]["listeners"] == [{
        "name": "internal", "protocol": "HTTP", "port": 8080,
        "allowedRoutes": {"namespaces": {"from": "Selector",
                                         "selector": {"matchLabels": {"tools-gateway": "allowed"}}}}}]
    assert gateway["spec"]["gatewayClassName"] == "agentgateway"
    assert gateway["spec"]["infrastructure"]["parametersRef"] == {
        "group": "agentgateway.dev", "kind": "AgentgatewayParameters", "name": "tools"}
    # reached from inside the cluster only, and nothing beside the gateway in its pod
    assert params["spec"]["service"]["spec"] == {"type": "ClusterIP"} and "deployment" not in params["spec"]
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "kobo", "namespace": "kobo"}]
    assert {(g, r) for rule in role["rules"] for g in rule["apiGroups"] for r in rule["resources"]} == {
        ("", "secrets"), ("gateway.networking.k8s.io", "httproutes"),
        ("agentgateway.dev", "agentgatewaybackends"), ("agentgateway.dev", "agentgatewaypolicies")}
    for f in folder.iterdir():
        assert f.read_text().startswith("# "), f"{f.name} says what it is for first"


def test_the_example_values_name_the_images_the_block_copies():
    values = yaml.safe_load((EXAMPLES / "stack" / "tool-gateway" / "values.yaml").read_text())
    assert values["image"]["registry"] == "{region}-docker.pkg.dev/{project}/apps"
    gw = Stack.model_validate({"cluster": CLUSTER, "apps": [{"name": "kobo", "repo": "o/kobo"}],
                               **yaml.safe_load(_block())}).tool_gateway
    wanted = {i.to.split(":")[0]: f"{i.to.split(':')[1]}@{i.digest}" for i in gw.images}
    assert {values[part]["image"]["repository"]: values[part]["image"]["tag"] for part in ("controller", "proxy")} \
        == wanted
    # the example stack files do not carry the block yet
    for name in ("stack.yaml", "stack-trial.yaml", "dogfood.yaml"):
        assert "tool_gateway" not in (EXAMPLES / name).read_text()
