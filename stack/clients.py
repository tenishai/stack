"""The hands the installer uses: Gojira's API, kubectl, gh and gcloud, with
crane for images and helm for the charts of the tool gateway.

Each is a small class over the real tool with the handful of calls the steps
need, and a Protocol so tests run the steps against fakes (tests/fakes.py).
Nothing here decides anything; `steps.py` does.

Secret values pass through `KubectlClient.apply_secret` and are never logged,
echoed into an exception, or kept after the call.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

import httpx

log = logging.getLogger("stack")


class ToolError(RuntimeError):
    """A tool said no. The message is the tool's own sentence, trimmed."""


# What gh prints when GitHub declines a merge for a reason a person settles: a
# branch rule wants a review or a check, the head moved. Anything else from
# `gh pr merge` is the call failing.
_MERGE_REFUSAL = re.compile(
    r"rule violations|not mergeable|review (is )?required|required status check"
    r"|protected branch|base branch was modified|cannot be cleanly created",
    re.IGNORECASE,
)


def merge_refused(exc: ToolError) -> bool:
    """GitHub refused THIS merge (a person's merge now) rather than the call
    failing (a stop). Mirrors gojira.github.merge_refused, text side only."""
    return bool(_MERGE_REFUSAL.search(str(exc)))


def tool_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment every tool runs in: the operator's own, minus a
    PYTHONPATH (someone else's site-packages), plus what the caller pins —
    `KUBECONFIG` and `CLOUDSDK_CORE_ACCOUNT` from a profile (`stack ui`), so
    no shell export is relied on and no context accident can happen."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env.update(extra or {})
    return env


def _run(args: list[str], *, stdin: str | None = None, check: bool = True, timeout: int = 120,
         env: dict[str, str] | None = None) -> str:
    try:
        proc = subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout,
                              env=env or tool_env())
    except subprocess.TimeoutExpired:
        raise ToolError(f"{' '.join(args[:3])} did not answer in {timeout}s") from None
    if check and proc.returncode != 0:
        raise ToolError(f"{' '.join(args[:3])} failed: {proc.stderr.strip()[:400]}")
    return proc.stdout


# --- Gojira -----------------------------------------------------------------


@dataclass
class AppRow:
    id: int
    name: str
    status: str
    setup_pr_url: str = ""


class GojiraClient(Protocol):
    url: str   # where a person finds the app's page ("" for a fake)
    def clusters(self) -> list[dict]: ...
    def register_cluster(self, name: str, gcp_project: str, location: str, gke_cluster: str, ar_repo: str) -> None: ...
    def apps(self) -> list[AppRow]: ...
    def app(self, app_id: int) -> AppRow: ...
    def connect(self, name: str, repo: str, workload_class: str, environment: str, namespace: str,
                auto_merge: bool) -> AppRow: ...
    def provision(self, app_id: int) -> None: ...
    def sync(self, app_id: int) -> AppRow: ...
    def upgrade(self, app_id: int, image: str) -> AppRow: ...
    def connect_contract(self, name: str, contract: str, base_files: dict[str, str], environment: str,
                         namespace: str) -> AppRow: ...
    def contract_of(self, app_id: int) -> tuple[str, dict[str, str]]: ...
    def set_contract(self, app_id: int, contract: str, base_files: dict[str, str]) -> None: ...
    def api_token(self) -> str: ...
    def health(self) -> dict: ...


def _error(r) -> str:
    try:
        return str(r.json().get("error") or r.text[:200])
    except ValueError:
        return r.text[:200]


class UpgradeUnsupported(ToolError):
    """This Gojira has no `POST /api/v1/apps/{id}/image` (before gojira#178):
    the upgrade lands the pin itself, the old way."""


class _Reconnecting:
    """The Gojira client's HTTP calls, each tried again once on a dropped
    connection after the tunnel is reopened. Every call Gojira takes is
    idempotent or answers the same twice (a GET; a POST that connects says
    "already connected"; a provision or a contract is re-entrant)."""

    def __init__(self, gojira: HttpGojira):
        self._g = gojira

    def _call(self, method: str, *args, **kwargs):
        try:
            return getattr(self._g._client, method)(*args, **kwargs)
        except httpx.TransportError:
            self._g._reconnect()
            return getattr(self._g._client, method)(*args, **kwargs)

    def get(self, *a, **k):
        return self._call("get", *a, **k)

    def post(self, *a, **k):
        return self._call("post", *a, **k)

    def put(self, *a, **k):
        return self._call("put", *a, **k)


class HttpGojira:
    """Gojira over HTTP, with the bearer token read from its own Secret.

    The URL is either given (a front door) or a port-forward the installer
    opens on the Service in Gojira's namespace. The token is read once from
    `gojira-github-app/api_token`, the way `make install` prints it.
    """

    def __init__(self, kubectl: KubectlClient, url: str = "", namespace: str = "gojira",
                 port: int = 18097):
        self._kubectl = kubectl
        self._ns = namespace
        self._port = port
        self._pf: subprocess.Popen | None = None
        if not url:
            self._pf = kubectl.port_forward(namespace, "svc/gojira", port, 80)
            url = f"http://127.0.0.1:{port}"
        self.url = url.rstrip("/")
        self._token = kubectl.secret_value(namespace, "gojira-github-app", "api_token")
        self._client = httpx.Client(base_url=self.url, timeout=600,
                                    headers={"Authorization": f"Bearer {self._token}"})
        self._http = _Reconnecting(self)
        self._wait_healthy()

    def _wait_healthy(self) -> None:
        for _ in range(30):
            try:
                if self._client.get("/healthz").status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(1)
        raise ToolError(f"Gojira at {self.url} did not answer /healthz")

    def _reconnect(self) -> None:
        """The port-forward dropped (a fresh cluster's control plane settling;
        the stranger run of 2026-12-13 lost it thirteen minutes into a run and
        the run died on a connection reset). Open it again and wait for Gojira;
        a front door given by URL has no tunnel to reopen."""
        if self._pf is None:
            raise ToolError(f"Gojira at {self.url} dropped the connection")
        self._pf.terminate()
        self._pf = self._kubectl.port_forward(self._ns, "svc/gojira", self._port, 80)
        self._wait_healthy()

    def close(self) -> None:
        if self._pf:
            self._pf.terminate()

    def api_token(self) -> str:
        return self._token

    def health(self) -> dict:
        # identity-exempt (the kubelet probe carries no IAP); carries the running
        # version so a reader with curl learns what this is without kubectl
        return self._http.get("/healthz").json()

    def clusters(self) -> list[dict]:
        return self._http.get("/api/v1/clusters").json()["clusters"]

    def register_cluster(self, name, gcp_project, location, gke_cluster, ar_repo) -> None:
        # Registration is the UI's form today (no JSON route yet); it answers 303.
        r = self._http.post("/clusters", data={
            "name": name, "gcp_project": gcp_project, "location": location,
            "gke_cluster": gke_cluster, "ar_repo": ar_repo,
        }, follow_redirects=False)
        if r.status_code not in (200, 303):
            raise ToolError(f"register cluster {name}: {r.status_code} {r.text[:200]}")

    @staticmethod
    def _row(a: dict) -> AppRow:
        return AppRow(id=a["id"], name=a["name"], status=a["status"], setup_pr_url=a.get("setup_pr_url") or "")

    def apps(self) -> list[AppRow]:
        return [self._row(a) for a in self._http.get("/api/v1/apps").json()["apps"]]

    def app(self, app_id: int) -> AppRow:
        return self._row(self._http.get(f"/api/v1/apps/{app_id}").json())

    def connect(self, name, repo, workload_class, environment, namespace, auto_merge) -> AppRow:
        r = self._http.post("/api/v1/apps", json={
            "name": name, "repo_full_name": repo, "workload_class": workload_class,
            "environments": [{"name": environment, "namespace": namespace}],
            "auto_merge_setup_pr": auto_merge,
        })
        if r.status_code >= 400:
            raise ToolError(f"connect {name}: {r.status_code} {r.json().get('error', r.text[:200])}")
        return self.app(r.json()["id"])

    def connect_contract(self, name, contract, base_files, environment, namespace) -> AppRow:
        """An app with no repository (gojira#198): Gojira stores the contract and
        the base files, copies the image and applies it. A Gojira from before
        that refuses the body for its missing repo_full_name."""
        r = self._http.post("/api/v1/apps", json={
            "name": name, "contract": contract, "base_files": base_files,
            "environments": [{"name": environment, "namespace": namespace}],
        })
        if r.status_code == 422 and "repo_full_name" in r.text and "contract" not in r.text:
            raise ToolError(f"connect {name}: this Gojira predates apps without a repository (v1.8.1); "
                            "press Run install.sh again for a newer Gojira, or give the app a deploy_repo:")
        if r.status_code >= 400:
            raise ToolError(f"connect {name}: {r.status_code} {_error(r)}")
        return self.app(r.json()["id"])

    def contract_of(self, app_id: int) -> tuple[str, dict[str, str]]:
        body = self._http.get(f"/api/v1/apps/{app_id}").json()
        return body.get("contract") or "", body.get("base_files") or {}

    def set_contract(self, app_id: int, contract: str, base_files: dict[str, str]) -> None:
        r = self._http.put(f"/api/v1/apps/{app_id}/contract", json={"contract": contract, "base_files": base_files})
        if r.status_code >= 400:
            raise ToolError(f"new contract for app {app_id}: {r.status_code} {_error(r)}")

    def provision(self, app_id: int) -> None:
        r = self._http.post(f"/api/v1/apps/{app_id}/provision")
        if r.status_code >= 400:
            raise ToolError(f"provision {app_id}: {r.status_code} {r.text[:200]}")

    def sync(self, app_id: int) -> AppRow:
        r = self._http.post(f"/api/v1/apps/{app_id}/sync")
        if r.status_code >= 400:
            raise ToolError(f"sync {app_id}: {r.status_code} {r.text[:200]}")
        return self.app(app_id)

    def upgrade(self, app_id: int, image: str) -> AppRow:
        """One call (gojira#178): Gojira copies the image into its registry,
        writes the pin into the deploy repo as itself, applies, waits for the
        roll and records the press. A route-less 404 is an older Gojira; a
        404 with Gojira's own `error` is the app missing."""
        r = self._http.post(f"/api/v1/apps/{app_id}/image", json={"image": image})
        if r.status_code == 404 and "error" not in (r.json() if r.headers.get("content-type", "").startswith("application/json") else {}):
            raise UpgradeUnsupported(f"Gojira at {self.url} has no image upgrade route (before v1.5.0)")
        if r.status_code >= 400:
            try:
                why = r.json().get("error") or r.text[:300]
            except ValueError:
                why = r.text[:300]
            raise ToolError(f"upgrade {app_id}: Gojira refused: {why}")
        return self.app(app_id)


# --- kubectl ----------------------------------------------------------------


class KubectlClient(Protocol):
    def current_context(self) -> str: ...
    def list_contexts(self) -> list[str]: ...
    def namespace_exists(self, ns: str) -> bool: ...
    def namespaces(self) -> list[str] | None: ...
    def secret_exists(self, ns: str, name: str) -> bool: ...
    def secret_value(self, ns: str, name: str, key: str) -> str: ...
    def apply_secret(self, ns: str, name: str, data: dict[str, str]) -> None: ...
    def ensure_namespace(self, ns: str) -> None: ...
    def configmap_exists(self, ns: str, name: str) -> bool: ...
    def configmap_value(self, ns: str, name: str, key: str) -> str: ...
    def apply_configmap(self, ns: str, name: str, data: dict[str, str]) -> None: ...
    def apply_file(self, path: str) -> str: ...
    def delete_file(self, path: str) -> str: ...
    def crd_exists(self, name: str) -> bool: ...
    def pods_ready(self, ns: str, image: str = "") -> tuple[int, int]: ...
    def logs_grep(self, ns: str, deploy: str, pattern: str, since: str = "10m") -> str | None: ...
    def deployed_image(self, ns: str, deploy: str) -> str: ...
    def restart(self, ns: str, deploy: str) -> None: ...
    def exec(self, ns: str, deploy: str, args: list[str]) -> str: ...
    def port_forward(self, ns: str, target: str, local: int, remote: int) -> subprocess.Popen: ...


class GcloudClient(Protocol):
    def projects(self) -> list[dict[str, str]]: ...
    def account(self) -> str: ...
    def artifact_images(self, registry: str) -> list[str]: ...
    def delete_artifact_image(self, image: str) -> None: ...
    def delete_bucket(self, name: str) -> bool: ...
    def accounts(self) -> list[str]: ...


def pods_summary(rows: list[tuple[bool, str, list[bool]]], image: str = "") -> tuple[int, int]:
    """(ready, total) over pods as (deleting, pod image, container ready flags).
    A pod being deleted is not counted at all: it is on its way out, and its
    containers report ready until they stop. With `image` given (the deployment's
    `repo:tag@digest`), only pods of that repo count, and one is ready only when
    it runs that exact image: a roll's receipt is the NEW pods, not the old one
    still terminating under a template that already names the new digest
    (kobo on prod, 2026-11-30: "rolled, 1/1 pods" while the new pod was Pending).
    Without `image`, the whole namespace, as the install's "N/N pods ready"."""
    repo = image.split("@", 1)[0].rsplit(":", 1)[0] if image else ""
    total = ready = 0
    for deleting, pod_image, readys in rows:
        if deleting:
            continue
        if image and not pod_image.startswith(repo):
            continue
        total += 1
        if readys and all(readys) and (not image or pod_image == image):
            ready += 1
    return ready, total


class KubectlCLI:
    def __init__(self, context: str = "", env: dict[str, str] | None = None):
        self._ctx = ["--context", context] if context else []
        self._env = tool_env(env)
        if not shutil.which("kubectl"):
            raise ToolError("kubectl is not on PATH")
        # Every call answers or fails within seconds: a context whose cluster is
        # gone, unreachable or wants an interactive login must not hang the
        # installer (a stranger's first run sat in a secret read until ^C,
        # 2026-10-14). Not on port-forward, which is meant to live.
        self._base = ["kubectl", *self._ctx, "--request-timeout=20s"]

    def _k(self, *args: str, stdin: str | None = None, check: bool = True, timeout: int = 60) -> str:
        return _run([*self._base, *args], stdin=stdin, check=check, timeout=timeout, env=self._env)

    def _exists(self, ns: str, kind: str, name: str) -> bool:
        return subprocess.run([*self._base, "-n", ns, "get", kind, name], capture_output=True, timeout=60,
                              env=self._env).returncode == 0

    def current_context(self) -> str:
        """The context calls go to: the configured one, else kubectl's current."""
        if self._ctx:
            return self._ctx[1]
        return _run(["kubectl", "config", "current-context"], check=False, timeout=30,
                    env=self._env).strip() or "(none)"

    def list_contexts(self) -> list[str]:
        """Every context the kubeconfig knows, as a pick for the page. A
        kubeconfig the profile named that is missing or unreadable is a
        ToolError the page shows as a note, not a page that breaks."""
        # `-o name`, one per line: the table form marks the current context
        # with a `*` in its first column, and the first-column read offered
        # a cluster called "*" (found on the add-profile form, 2026-11-30).
        out = _run([*self._base, "config", "get-contexts", "-o", "name"], check=False, timeout=30, env=self._env)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def namespace_exists(self, ns: str) -> bool:
        return subprocess.run([*self._base, "get", "ns", ns], capture_output=True, timeout=60,
                              env=self._env).returncode == 0

    def namespaces(self) -> list[str] | None:
        """Every namespace on the cluster, or None when the cluster cannot be read
        at all (a dead server, a stranger's context). A reachable cluster with no
        Gojira namespace lists fine and is not in it — that is the empty case, not
        the unreadable one."""
        r = subprocess.run([*self._base, "get", "ns", "--no-headers"], capture_output=True, text=True,
                           timeout=60, env=self._env)
        if r.returncode != 0:
            return None
        return [ln.split()[0] for ln in r.stdout.splitlines()
                if ln.strip() and ln.split()[0] != "NAME"]

    def secret_exists(self, ns, name) -> bool:
        return self._exists(ns, "secret", name)

    def secret_value(self, ns, name, key) -> str:
        # The dot in a key (config.yaml) is a path step to JSONPath unless escaped,
        # as in configmap_value below: unescaped it reads back empty.
        path = key.replace(".", "\\.")
        out = self._k("-n", ns, "get", "secret", name, "-o", f"jsonpath={{.data.{path}}}")
        return base64.b64decode(out).decode()

    def apply_secret(self, ns, name, data) -> None:
        # Built as a manifest on stdin: values never appear on a command line.
        doc = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
               "metadata": {"name": name, "namespace": ns},
               "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}
        self._k("apply", "-f", "-", stdin=json.dumps(doc))

    def ensure_namespace(self, ns) -> None:
        # Applied, not created: present is fine. Gojira's own namespace step
        # puts its labels on it when it provisions.
        self._k("apply", "-f", "-", stdin=json.dumps(
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": ns}}))

    def configmap_exists(self, ns, name) -> bool:
        return self._exists(ns, "configmap", name)

    def configmap_value(self, ns, name, key) -> str:
        # A key with a dot (identity.toml) is a path step to JSONPath unless the
        # dot is escaped: unescaped it read back empty, so every rerun rewrote
        # cabal's configmap and restarted cabal (the stranger run, 2026-12-13).
        path = key.replace(".", "\\.")
        return self._k("-n", ns, "get", "configmap", name, "-o", f"jsonpath={{.data.{path}}}",
                       check=False).strip()

    def apply_configmap(self, ns, name, data) -> None:
        doc = {"apiVersion": "v1", "kind": "ConfigMap",
               "metadata": {"name": name, "namespace": ns}, "data": data}
        self._k("apply", "-f", "-", stdin=json.dumps(doc))

    def apply_file(self, path) -> str:
        """`kubectl apply -f <path>`: one file, or a folder (every .yaml, .yml
        and .json file in it, in name order, not its subfolders)."""
        return self._k("apply", "-f", path).strip()

    def delete_file(self, path) -> str:
        """Delete what a file or a folder of files names. An object that is not
        there is not an error. kubectl waits for each delete to finish, for two
        minutes at most; the wrapper waits a little longer than kubectl."""
        return self._k("delete", "-f", path, "--ignore-not-found", "--timeout=120s", timeout=150).strip()

    def crd_exists(self, name) -> bool:
        """Whether the cluster serves this kind (`<plural>.<group>`)."""
        return subprocess.run([*self._base, "get", "crd", name], capture_output=True, timeout=60,
                              env=self._env).returncode == 0

    def pods_ready(self, ns, image: str = "") -> tuple[int, int]:
        out = self._k("-n", ns, "get", "pods", "-o",
                      "jsonpath={range .items[*]}{.metadata.deletionTimestamp}|{.spec.containers[0].image}|"
                      "{.status.containerStatuses[*].ready}{\"\\n\"}{end}",
                      check=False)
        rows = []
        for ln in out.splitlines():
            if not ln.strip():
                continue
            deleting, pod_image, readys = (ln.split("|", 2) + ["", ""])[:3]
            rows.append((bool(deleting.strip()), pod_image.strip(), [r == "true" for r in readys.split()]))
        return pods_summary(rows, image)

    def logs_grep(self, ns, deploy, pattern, since: str = "10m") -> str | None:
        out = self._k("-n", ns, "logs", f"deploy/{deploy}", f"--since={since}", check=False)
        m = re.search(pattern, out)
        return m.group(1) if m else None

    def deployed_image(self, ns, deploy) -> str:
        return self._k("-n", ns, "get", "deploy", deploy, "-o",
                       "jsonpath={.spec.template.spec.containers[0].image}", check=False).strip()

    def restart(self, ns, deploy) -> None:
        """Restart the deployment and wait for it to come back. The wait is given
        five minutes by kubectl and a little more by us: a Recreate pod on
        Autopilot can sit Pending for a node (the stranger run: cabal's restart
        was cut off at the wrapper's sixty seconds while its pod was Pending)."""
        self._k("-n", ns, "rollout", "restart", f"deploy/{deploy}")
        self._k("-n", ns, "rollout", "status", f"deploy/{deploy}", "--timeout=300s", timeout=330)

    def exec(self, ns, deploy, args) -> str:
        """Run `args` in the deployment's pod and return what it printed (both
        streams, the order they came). A non-zero exit is a ToolError carrying
        the exit code and the last lines; a setup command may take minutes
        (kobo's bootstrap makes repos and buckets), so this one waits ten."""
        cmd = [*self._base, "-n", ns, "exec", f"deploy/{deploy}", "--", *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, env=self._env,
                                  stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise ToolError(f"{' '.join(args)} in {ns}/{deploy} did not finish in 600s") from None
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0:
            tail = " | ".join(ln.strip() for ln in out.strip().splitlines()[-5:])
            raise ToolError(f"exit {proc.returncode}: {tail[:600]}")
        return out

    def port_forward(self, ns, target, local, remote) -> subprocess.Popen:
        return subprocess.Popen(["kubectl", *self._ctx, "-n", ns, "port-forward", target, f"{local}:{remote}"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self._env)


class GcloudCLI:
    """gcloud, for the two lookups the profile's env-file page needs: the
    account logged in as, and the list of projects the operator can see
    (projectId + display name, so a name like 'untitled' can be told apart
    from the project it holds)."""

    def __init__(self, env: dict[str, str] | None = None):
        self._env = tool_env(env)
        if not shutil.which("gcloud"):
            raise ToolError("gcloud is not on PATH")

    def account(self) -> str:
        out = _run(["gcloud", "config", "list", "--format="
                    "value(core.account)"], check=False, timeout=30, env=self._env).strip()
        return out or "(not set)"

    def accounts(self) -> list[str]:
        """Every account gcloud is logged in as on this machine, for the
        profile form's pick (one account = prefilled, several = offered)."""
        out = _run(["gcloud", "auth", "list", "--format=value(account)"], check=False, timeout=30, env=self._env)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def projects(self) -> list[dict[str, str]]:
        out = _run(["gcloud", "projects", "list", "--format="
                    "value(projectId,name,projectNumber)"], check=False, timeout=60, env=self._env)
        rows = []
        for line in out.splitlines():
            parts = line.split()
            if not parts:
                continue
            row = {"projectId": parts[0], "name": parts[1] if len(parts) > 1 else "",
                   "projectNumber": parts[2] if len(parts) > 2 else ""}
            rows.append(row)
        return rows

    # --- what Remove deletes that Gojira does not know about ---

    def artifact_images(self, registry: str) -> list[str]:
        """Every image (package path) under `registry`, a `<region>-docker.pkg.dev/<project>/<repo>[/<path>]`."""
        out = _run(["gcloud", "artifacts", "docker", "images", "list", registry, "--format=value(package)",
                    "--include-tags"], check=False, timeout=120, env=self._env)
        return sorted({ln.strip() for ln in out.splitlines() if ln.strip()})

    def delete_artifact_image(self, image: str) -> None:
        """Every version of `image`, tags included."""
        _run(["gcloud", "artifacts", "docker", "images", "delete", image, "--delete-tags", "--quiet"],
             timeout=300, env=self._env)

    def delete_bucket(self, name: str) -> bool:
        """The bucket and everything in it; False when there is no such bucket."""
        probe = subprocess.run(["gcloud", "storage", "buckets", "describe", f"gs://{name}"], capture_output=True,
                               text=True, timeout=60, env=self._env)
        if probe.returncode != 0:
            return False
        _run(["gcloud", "storage", "rm", "-r", f"gs://{name}", "--quiet"], timeout=600, env=self._env)
        return True


# --- gh ---------------------------------------------------------------------


class GitHubClient(Protocol):
    def repo_exists(self, repo: str) -> bool: ...
    def create_repo(self, repo: str) -> None: ...
    def push_files(self, repo: str, files: dict[str, str], message: str) -> int: ...
    def read_file(self, repo: str, path: str) -> str: ...
    def list_dir(self, repo: str, path: str) -> list[str]: ...   # file names under a path, default branch
    def open_pr(self, repo: str, files: dict[str, str], title: str, body: str, branch: str) -> str: ...
    def pr_state(self, pr_url: str) -> str: ...
    def merge_pr(self, pr_url: str) -> None: ...
    def dispatch(self, repo: str, workflow: str) -> None: ...
    def last_run(self, repo: str, workflow: str) -> tuple[str, str]: ...
    def login(self) -> str: ...
    def org_access(self, org: str) -> str: ...
    def orgs(self) -> list[str]: ...     # the organizations gh's account belongs to; [] when not logged in
    # The full name GitHub answers for `repo` after any rename forward: the same
    # name when it exists as such, the renamed repo's name when the old name
    # forwards to it, "" when nothing answers. A clone follows the forward.
    def repo_resolves(self, repo: str) -> str: ...
    # Slice 4 (the GitHub App pause card, criterion 3): the card's Done button runs
    # three checks. (a) the pem parses as a private key and (b) a JWT signed with it
    # answers GET /app with that id; both in one call so the card names a failure.
    def app_identity(self, app_id: str, pem_path: str) -> str: ...
    # (c) the App's installations reach every repo in `repos`: listed by an
    # installation, or owned by an account the App is installed on for all repos.
    def installation_covers(self, app_id: str, pem_path: str, repos: list[str]) -> str: ...
    # The id of the App's installation on an org (kobo's config wants it).
    def installation_id(self, app_id: str, pem_path: str, org: str) -> str: ...


# What an install with no GitHub of its own says when something asks for one.
NO_GITHUB = ("this install has no GitHub (github: false in the stack file): it makes no repositories, and the "
             "apps' own files are read from their public repos")


class PublicGitHub:
    """GitHub for an install with none of its own (`github: false`). The apps'
    upstream repos are public, so their files are read anonymously over HTTPS:
    no gh, no login, no organization. Anything that would write to GitHub or
    needs an account is refused with NO_GITHUB. A file is read from
    raw.githubusercontent.com (not the REST API, whose anonymous limit is 60
    calls an hour); a directory listing and a repo's name take one API call."""

    RAW = "https://raw.githubusercontent.com"
    API = "https://api.github.com"

    def __init__(self, env: dict[str, str] | None = None, http: httpx.Client | None = None):
        self._http = http or httpx.Client(timeout=30, follow_redirects=True,
                                          headers={"Accept": "application/vnd.github+json"})

    def _get(self, url: str) -> httpx.Response | None:
        try:
            r = self._http.get(url)
        except httpx.HTTPError as exc:
            raise ToolError(f"could not reach GitHub: {exc}") from None
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise ToolError(f"GitHub answered {r.status_code} for {url}"
                            + (" (the anonymous limit is 60 API calls an hour; wait, or try again later)"
                               if r.status_code in (403, 429) else ""))
        return r

    def read_file(self, repo, path) -> str:
        r = self._get(f"{self.RAW}/{repo}/HEAD/{path}")
        if r is None:
            raise ToolError(f"{repo} has no {path} (or is not a public repository)")
        return r.text

    def list_dir(self, repo, path) -> list[str]:
        r = self._get(f"{self.API}/repos/{repo}/contents/{path}")
        if r is None:
            raise ToolError(f"{repo} has no {path} (or is not a public repository)")
        return [e["name"] for e in r.json() if isinstance(e, dict) and e.get("type") == "file"]

    def repo_resolves(self, repo) -> str:
        r = self._get(f"{self.API}/repos/{repo}")
        return str(r.json().get("full_name", "")) if r is not None else ""

    def repo_exists(self, repo) -> bool:
        return bool(self.repo_resolves(repo))

    def orgs(self) -> list[str]:
        return []

    def login(self) -> str:
        raise ToolError(NO_GITHUB)

    def org_access(self, org) -> str:
        return NO_GITHUB

    def _refuse(self, *_a, **_k):
        raise ToolError(NO_GITHUB)

    create_repo = push_files = open_pr = pr_state = merge_pr = dispatch = last_run = _refuse
    app_identity = installation_covers = installation_id = _refuse


def github_for(stack, env: dict[str, str] | None = None, gh: Callable | None = None) -> GitHubClient:
    """The GitHub an install speaks to: the anonymous public reader when the
    stack file says `github: false`, else gh as the operator (`gh`, a factory
    taking env=, so the UI's fakes stand in)."""
    if stack is not None and not stack.github:
        return PublicGitHub(env)
    return (gh or GhCLI)(env=env)


class GhCLI:
    def __init__(self, env: dict[str, str] | None = None):
        self._env = tool_env(env)
        if not shutil.which("gh"):
            raise ToolError("gh is not on PATH")

    def _gh(self, *args: str, check: bool = True, timeout: int = 120) -> str:
        return _run(["gh", *args], check=check, timeout=timeout, env=self._env)

    def login(self) -> str:
        """The account gh is logged in as, or a ToolError saying it isn't."""
        out = self._gh("api", "user", "--jq", ".login", check=False).strip()
        if not out:
            raise ToolError("gh is not logged in (gh auth login)")
        return out

    def orgs(self) -> list[str]:
        """The organizations gh's account belongs to, for the four-things pick;
        empty when gh is not logged in."""
        out = self._gh("api", "user/orgs", "--paginate", "--jq", ".[].login", check=False)
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def org_access(self, org: str) -> str:
        """Why gh cannot see `org`'s repos, or "" when it can. SAML SSO never
        says 401: a token without the org's SSO grant lists none of its repos
        and `orgs/<org>` answers 403 naming SAML (gotcha, 2026-10-22)."""
        proc = subprocess.run(["gh", "api", f"orgs/{org}"], capture_output=True, text=True,
                              env=self._env, timeout=60)
        if proc.returncode == 0:
            return ""
        if "SAML" in proc.stderr or "SSO" in proc.stderr:
            return (f"your gh token has no SSO grant for {org}: on github.com, the token's "
                    "Configure SSO -> Authorize, then `gh auth login --with-token`")
        if "404" in proc.stderr:
            user = subprocess.run(["gh", "api", f"users/{org}"], capture_output=True, text=True,
                                  env=self._env, timeout=60)
            return "" if user.returncode == 0 else f"gh finds no org or user named {org}"
        return f"gh cannot read org {org}: {proc.stderr.strip()[:200]}"

    @staticmethod
    def _split(pr_url: str) -> tuple[str, str]:
        m = re.match(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)$", pr_url)
        if not m:
            raise ToolError(f"not a pull request URL: {pr_url}")
        return m.group(1), m.group(2)

    def repo_exists(self, repo) -> bool:
        return subprocess.run(["gh", "repo", "view", repo, "--json", "name"], capture_output=True,
                              env=self._env).returncode == 0

    def repo_resolves(self, repo) -> str:
        """The name `repo` answers as ("" when there is no such repo). gh api
        prints GitHub's error body on stdout when the call fails (a 404 is
        `{"message":"Not Found",…}`) and --jq does not run on it, so only an
        owner/name counts as an answer: anything else was not one."""
        out = self._gh("api", f"repos/{repo}", "--jq", ".full_name", check=False).strip()
        return out if re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", out) else ""

    def create_repo(self, repo) -> None:
        self._gh("repo", "create", repo, "--private",
                 "--description", "Deploy repo for a published image, managed by the stack installer (Gojira image:)")

    def push_files(self, repo, files, message) -> int:
        """Write `files` onto the repo's default branch and push; the number of
        files that changed (0 means nothing was pushed). Direct to the branch:
        this is a repo the installer made for exactly this content."""
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            self._gh("repo", "clone", repo, tmp, "--", "--quiet")
            git = ["git", "-C", tmp]
            if subprocess.run([*git, "rev-parse", "--verify", "HEAD"], capture_output=True,
                              env=self._env).returncode != 0:
                _run([*git, "symbolic-ref", "HEAD", "refs/heads/main"], env=self._env)      # an empty repo: start main
            changed = 0
            for rel, content in files.items():
                target = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                if os.path.exists(target) and open(target).read() == content:
                    continue
                with open(target, "w") as fh:
                    fh.write(content)
                _run([*git, "add", "--", rel], env=self._env)
                changed += 1
            if changed:
                _run([*git, "commit", "-q", "-s", "-m", message], env=self._env)
                _run([*git, "push", "-q", "-u", "origin", "HEAD"], env=self._env)
            return changed

    def read_file(self, repo, path) -> str:
        out = self._gh("api", f"repos/{repo}/contents/{path}", "--jq", ".content")
        return base64.b64decode(out).decode()

    def list_dir(self, repo, path) -> list[str]:
        """The files (not directories) under `path` on the default branch. A stranger
        clones nothing: an upstream's k8s/base is read from here when no clone is
        under --repos."""
        out = self._gh("api", f"repos/{repo}/contents/{path}", "--jq", '.[] | select(.type == "file") | .name')
        return [ln.strip() for ln in out.splitlines() if ln.strip()]

    def open_pr(self, repo, files, title, body, branch) -> str:
        """A PR carrying exactly `files` on `branch`, opened or found. A rerun
        finds the open PR and answers its URL; the branch is force-pushed so
        the PR always shows the latest content."""
        import tempfile
        existing = json.loads(self._gh("pr", "list", "-R", repo, "--head", branch,
                                       "--state", "open", "--json", "url"))
        with tempfile.TemporaryDirectory() as tmp:
            self._gh("repo", "clone", repo, tmp, "--", "--quiet")
            git = ["git", "-C", tmp]
            _run([*git, "checkout", "-q", "-B", branch], env=self._env)
            for rel, content in files.items():
                target = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w") as fh:
                    fh.write(content)
                _run([*git, "add", "--", rel], env=self._env)
            _run([*git, "commit", "-q", "-s", "-m", title], env=self._env)
            _run([*git, "push", "-q", "-f", "-u", "origin", branch], env=self._env)
            if existing:
                return existing[0]["url"]
            out = self._gh("pr", "create", "-R", repo, "--head", branch,
                           "--title", title, "--body", body)
            return out.strip().splitlines()[-1]

    def pr_state(self, pr_url) -> str:
        repo, num = self._split(pr_url)
        out = self._gh("pr", "view", num, "-R", repo, "--json", "state,mergedAt")
        d = json.loads(out)
        return "merged" if d.get("mergedAt") else d["state"].lower()

    def merge_pr(self, pr_url) -> None:
        repo, num = self._split(pr_url)
        self._gh("pr", "merge", num, "-R", repo, "--squash", "--delete-branch")

    def dispatch(self, repo, workflow) -> None:
        self._gh("workflow", "run", workflow, "-R", repo)

    def last_run(self, repo, workflow) -> tuple[str, str]:
        out = self._gh("run", "list", "-R", repo, "--workflow", workflow, "--limit", "1",
                       "--json", "status,conclusion")
        rows = json.loads(out)
        if not rows:
            return "none", ""
        return rows[0]["status"], rows[0].get("conclusion") or ""

    # --- the GitHub App pause card (slice 4, criterion 3) --------------------
    #
    # The card's Done button asks two App-level questions that `gh` cannot ask
    # (gh authenticates as the operator, not as the App). Both are answered with
    # the App's own private key: an RS256 JWT signed with it authenticates the App
    # to api.github.com (the same mechanism Gojira uses in gojira/github.py), and
    # the App's installation access token lists what the App can actually reach.
    # The pem's bytes never leave these methods: they are read from disk and used
    # only to sign, never put on a line, in a header body we log, or in the env
    # file (which stores the *path*, not the key).

    _API = "https://api.github.com"

    def _app_jwt(self, app_id: str, private_key: str) -> str:
        """A short-lived RS256 JWT signed with the App's private key, the way a
        GitHub App authenticates (iat back-dated 60s to tolerate clock skew; exp
        within GitHub's 10-minute cap)."""
        import jwt

        now = int(time.time())
        return jwt.encode({"iat": now - 60, "exp": now + 540, "iss": app_id},
                          private_key, algorithm="RS256")

    def app_identity(self, app_id: str, pem_path: str) -> str:
        """(a)+(b) of the card's checks, in one call, returning "" when both pass
        and a ToolError naming the failure otherwise. (a) the pem at `pem_path`
        exists and parses as an RSA private key; (b) a JWT signed with it answers
        GET /app with exactly `app_id`. `app_id` is the value the card will store.
        The pem's contents are read here and used only to sign — never logged."""
        pem = Path(pem_path).expanduser()
        # (a) parses as a private key
        try:
            if not pem.exists():
                raise ToolError(f"no such pem file: {pem}")
            key = pem.read_text()
            # PyJWT's RS256 sign exercises the key; a non-RSA or truncated key
            # raises here, not at the network call.
            self._app_jwt(app_id, key)
        except ToolError:
            raise
        except Exception as exc:  # a bad key (not RSA, truncated, wrong type)
            raise ToolError(f"that pem is not an RSA private key Gojira can sign with: {exc.__class__.__name__}")
        # (b) a JWT signed with it answers GET /app with that id
        try:
            r = httpx.get(f"{self._API}/app", timeout=30,
                          headers={"Authorization": f"Bearer {self._app_jwt(app_id, key)}",
                                  "Accept": "application/vnd.github+json"})
        except httpx.HTTPError as exc:
            raise ToolError(f"cannot reach api.github.com with that pem: {exc.__class__.__name__}")
        if r.status_code != 200:
            raise ToolError(f"api.github.com does not accept that pem as the App (HTTP {r.status_code})")
        got = str(r.json().get("id"))
        if got != str(app_id):
            raise ToolError(f"that pem is GitHub App {got}, not {app_id}: the id and the key do not belong to the same App")
        return ""

    def installation_id(self, app_id: str, pem_path: str, org: str) -> str:
        """The id of this App's installation on `org` — the number at the end of
        github.com/organizations/<org>/settings/installations/<id>, which kobo's
        config template wants — read with the App's own key (used only to sign).
        A ToolError when the App is not installed there."""
        key = Path(pem_path).expanduser().read_text()
        headers = {"Authorization": f"Bearer {self._app_jwt(app_id, key)}",
                   "Accept": "application/vnd.github+json"}
        try:
            r = httpx.get(f"{self._API}/app/installations", params={"per_page": 100}, timeout=30, headers=headers)
        except httpx.HTTPError as exc:
            raise ToolError(f"cannot list this App's installations: {exc}") from None
        if r.status_code != 200:
            raise ToolError(f"cannot list this App's installations (HTTP {r.status_code})")
        for inst in r.json():
            if str((inst.get("account") or {}).get("login", "")).lower() == org.lower():
                return str(inst["id"])
        raise ToolError(f"the App is not installed on {org}: install it there (all repositories) and press again")

    def installation_covers(self, app_id: str, pem_path: str, repos: list[str]) -> str:
        """(c) of the card's checks: do the App's installations reach every repo in
        `repos`? Returns "" when they do — a repo listed by an installation, or owned
        by an account the App is installed on for all repos — and raises a ToolError
        naming the repos they cannot reach otherwise. Signs with the key at `pem_path`
        the way app_identity does (read here, used only to sign); app_identity has
        already proved that id and key belong together, so this is only the walk."""
        if not repos:
            return ""
        key = Path(pem_path).expanduser().read_text()
        app_headers = {"Authorization": f"Bearer {self._app_jwt(app_id, key)}",
                       "Accept": "application/vnd.github+json"}
        reachable: set[str] = set()
        all_of: set[str] = set()   # owners every one of whose repos is covered
        try:
            installs = httpx.get(f"{self._API}/app/installations", timeout=30, headers=app_headers)
            if installs.status_code != 200:
                raise ToolError(f"cannot list this App's installations (HTTP {installs.status_code})")
            for inst in installs.json():
                owner = str((inst.get("account") or {}).get("login", "")).lower()
                if inst.get("repository_selection") == "all" and owner:
                    all_of.add(owner)
                    continue
                tok = httpx.post(f"{self._API}/app/installations/{inst['id']}/access_tokens",
                                 timeout=30, headers=app_headers)
                if tok.status_code != 201:
                    raise ToolError(f"cannot mint a token for the installation on {owner or inst['id']} "
                                    f"(HTTP {tok.status_code})")
                tok_headers = {"Authorization": f"Bearer {tok.json()['token']}",
                               "Accept": "application/vnd.github+json"}
                page = 1
                while True:
                    r = httpx.get(f"{self._API}/installation/repositories",
                                  params={"per_page": 100, "page": page}, timeout=30, headers=tok_headers)
                    if r.status_code != 200:
                        raise ToolError(f"cannot list the repos the installation on {owner} reaches "
                                        f"(HTTP {r.status_code})")
                    names = [str(repo["full_name"]).lower() for repo in r.json().get("repositories", [])]
                    reachable.update(names)
                    if len(names) < 100:
                        break
                    page += 1
        except httpx.HTTPError as exc:
            raise ToolError(f"cannot reach api.github.com to check coverage: {exc.__class__.__name__}")
        missing = sorted(x for x in set(repos)
                         if x.lower() not in reachable and x.split("/")[0].lower() not in all_of)
        if missing:
            raise ToolError("the App is not installed on: " + ", ".join(missing))
        return ""

# --- crane (registry-to-registry, no daemon) ---------------------------------


class CraneClient(Protocol):
    def digest(self, ref: str) -> str: ...
    def copy(self, src: str, dst: str) -> None: ...
    def tags(self, repo: str) -> list[str]: ...


class CraneCLI:
    """crane resolves digests and copies images between registries without a
    docker daemon; its auth comes from the operator's own docker credential
    helpers (`gcloud auth configure-docker <host>` for Artifact Registry)."""

    def __init__(self, env: dict[str, str] | None = None):
        self._env = tool_env(env)
        if not shutil.which("crane"):
            raise ToolError("crane is not on PATH (brew install crane); `stack upgrade` copies images with it")

    def digest(self, ref) -> str:
        return _run(["crane", "digest", ref], env=self._env).strip()

    def copy(self, src, dst) -> None:
        _run(["crane", "cp", src, dst], timeout=600, env=self._env)

    def tags(self, repo) -> list[str]:
        return _run(["crane", "ls", repo], env=self._env).split()


# --- helm (charts of a piece that is not a Gojira app) ------------------------


class HelmClient(Protocol):
    def upgrade_install(self, release: str, chart: str, version: str, namespace: str,
                        values_file: str | None = None) -> None: ...
    def uninstall(self, release: str, namespace: str) -> bool: ...


class HelmCLI:
    """helm, for the charts the stack file's `tool_gateway:` block names. Every
    call carries the install's kube context and the environment kubectl gets,
    so it cannot act on whichever cluster the shell points at."""

    WAIT = "10m0s"   # how long helm waits for a chart's pods; the wrapper waits a little longer

    def __init__(self, context: str = "", env: dict[str, str] | None = None):
        self._env = tool_env(env)
        if not shutil.which("helm"):
            raise ToolError("helm is not on PATH (brew install helm); the tool gateway's charts are installed with it")
        self._base = ["helm", *(["--kube-context", context] if context else [])]

    def upgrade_install(self, release, chart, version, namespace, values_file=None) -> None:
        """Install the chart, or bring a release that is there to this version
        and these values, and wait until its pods are ready. The values file is
        read by helm from the path; nothing in it is put on the command line."""
        args = [*self._base, "upgrade", "--install", release, chart, "--version", version,
                "-n", namespace, "--create-namespace"]
        if values_file:
            args += ["-f", values_file]
        _run([*args, "--wait", "--timeout", self.WAIT], timeout=630, env=self._env)

    def uninstall(self, release, namespace) -> bool:
        """Remove the release. False when there was no such release, which is
        not an error: a second run finds nothing to do."""
        args = [*self._base, "uninstall", release, "-n", namespace]
        try:
            proc = subprocess.run(args, capture_output=True, text=True, timeout=330, env=self._env)
        except subprocess.TimeoutExpired:
            raise ToolError(f"helm uninstall {release} did not answer in 330s") from None
        if proc.returncode == 0:
            return True
        if "release: not found" in proc.stderr.lower():
            return False
        raise ToolError(f"helm uninstall {release} failed: {proc.stderr.strip()[:400]}")


# --- cabal (over HTTP, against a port-forward) ------------------------------


class CabalClient(Protocol):
    def login(self, code: str) -> None: ...
    def mint(self, sub: str, scope: str, ttl_days: int) -> str: ...
    def operator_token(self) -> str: ...   # the token login got: cabal mints no long-lived operator tokens (cabal#403)


class HttpCabal:
    """cabal's two install-time calls, made directly: trade the bootstrap code
    for an operator token (`POST /auth/bootstrap`, what `cbl login` does) and
    mint a service token with it (`POST /admin/token/mint-service`, what
    `cbl token mint-service` does). The token lives in this object for the
    run and is written nowhere. No `cbl` on the machine, no CABAL_HOME.
    """

    def __init__(self, url: str, forward: Callable[[], subprocess.Popen] | None = None):
        # The port-forward is opened on demand, right before each call, and
        # reopened if it is gone: it cannot be opened at startup (the Service
        # does not exist yet on a fresh install) and it dies when the pod it
        # reached restarts (which the fresh-code step does on purpose).
        self._url, self._forward = url.rstrip("/"), forward
        self._pf: subprocess.Popen | None = None
        self._token = ""

    def _port_open(self) -> bool:
        u = urlparse(self._url)
        try:
            with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), timeout=1):
                return True
        except OSError:
            return False

    def ensure_tunnel(self, timeout: float = 60.0) -> None:
        """A port-forward that answers, opened or reopened as needed."""
        if self._port_open():
            return
        if self._forward is None:
            raise ToolError(f"nothing answers at {self._url} and no port-forward is configured")
        if self._pf is not None:
            self._pf.terminate()
        self._pf = self._forward()
        deadline = time.monotonic() + timeout
        while not self._port_open():
            if self._pf.poll() is not None or time.monotonic() > deadline:
                raise ToolError(f"the port-forward to cabal at {self._url} did not come up")
            time.sleep(1)

    def close(self) -> None:
        if self._pf is not None:
            self._pf.terminate()

    def _post(self, path: str, body: dict, what: str, token: str = "") -> dict:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        try:
            r = httpx.post(self._url + path, json=body, headers=headers, timeout=30.0)
        except httpx.HTTPError as exc:
            raise ToolError(f"{what}: could not reach cabal at {self._url}: {exc}") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ToolError(f"{what} failed: {str(detail).strip()[-200:]}")
        return r.json()

    def login(self, code) -> None:
        self.ensure_tunnel()
        body = self._post("/auth/bootstrap", {"code": code.strip().upper()}, "cabal login")
        self._token = str(body.get("access_token", ""))
        if not self._token:
            raise ToolError("cabal login did not return a token")

    def operator_token(self) -> str:
        """The operator token the bootstrap code was traded for. Since cabal 0.5.2
        (#403) `mint-service` refuses operator scope; an app that must act as the
        operator (kobo's switchboard) gets this token, which lives as long as
        cabal's `[cabal] operator_token_ttl_seconds` says."""
        if not self._token:
            raise ToolError("cabal: not logged in (the bootstrap code was never traded)")
        return self._token

    def mint(self, sub, scope, ttl_days) -> str:
        self.ensure_tunnel()
        if not self._token:
            raise ToolError("cabal mint: not logged in (the bootstrap code was never traded)")
        body = self._post("/admin/token/mint-service",
                          {"sub": sub, "scope": [scope], "aud": "cabal-core", "ttl_days": ttl_days},
                          "cabal mint", token=self._token)
        token = str(body.get("access_token", "")).strip()
        if token.count(".") != 2:
            raise ToolError("cabal mint did not return a JWT")
        return token
