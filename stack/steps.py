"""What `stack install` does, one app at a time, in the file's order.

Every step is idempotent: a second run finds each thing present and says so.
The installer does what a terminal can; the one thing it leaves to a person
is merging a setup PR on a repo that person owns (unless the app says
`auto_merge_setup_pr: true`), and while it waits it prints the link.

The order inside one app is the order the dogfood needed (2026-10-08):

  1. cluster objects   kubectl apply, once (a ClusterRole Gojira then binds)
  2. connect           POST /api/v1/apps, or find the existing row
  3. provision         wait until the row is active, awaiting_pr or failed
  4. configmaps        in the app's namespace (which provisioning created)
  5. secrets           same, from the sources in the file
  6. the setup PR      merge it (auto) or wait for a person, then /sync
  7. deploy            a reconnect that came back active deploys nothing
                       (tenishai/gojira#75), so dispatch the workflow by hand
  8. wait              for the app's pods to be ready
  9. bootstrap         cabal only: catch the bootstrap code from its log and
                       log in, so later apps can mint tokens on it
 10. setup             apps with `setup:`: run its command in the pod (kobo's
                       bootstrap makes the buckets, skills repo and personas),
                       restart if it says so, wait for the pods again. On a
                       fresh install, or when the app is asked for by name.

Secret values are resolved in step 5, from `Source`s, and go straight into
kubectl; they are never logged. `generate:` values are made once and kept in
a 600 file beside the stack file so a rerun reuses them (a second run must not
rotate a key the running app already holds).

A stack file with a `tool_gateway:` block has one piece that is not an app and
is installed before the apps (`install_tool_gateway`): images copied into the
install's registry by digest (crane), helm charts in the order written, a
folder of objects applied with kubectl, then the pods of one namespace ready.
Its name where apps are named is `tool-gateway`.

`stack upgrade` (stack#12) converges a changed stack file onto a running
install, one image app at a time: copy the release image into the install
registry if its digest isn't there (crane, from `releases:`), land the
one-line digest pin on the deploy repo (a PR someone merges, or a direct
push, per the file's `upgrade_gate`), press provision, let the setup PR
settle, and wait until the deployment runs the new digest. An app that
carries a `data_mount` is refused without --yes: back up the PVC first.

`stack config` writes a config file again from its `template:`. Step 5 leaves a
Secret that exists alone, so a setting changed in a template never reached a
running install. `config` fills the template again, compares it with what the
app holds, says which keys differ, and with --write writes them and restarts
the app. A key the template leaves as `<...>` keeps its running value; a key
only the running file has is kept. Key names are said, values never.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import secrets as _secrets
import shlex
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from stack import seed
from stack.clients import (
    AppRow,
    CabalClient,
    CraneClient,
    GitHubClient,
    GojiraClient,
    HelmClient,
    KubectlClient,
    ToolError,
    UpgradeUnsupported,
    merge_refused,
)
from stack.model import TOOL_GATEWAY, App, Source, Stack

log = logging.getLogger("stack")

ACTIVE, AWAITING_PR, FAILED = "active", "awaiting_pr", "failed"
WORKFLOW = "gojira-ci.yaml"
BOOTSTRAP_CODE = r"code=([A-Z0-9]{6})"
IMAGE_LINE = re.compile(r"(?m)^image:.*$")
DIGEST = re.compile(r"@(sha256:[0-9a-f]{64})")


def ref_parts(image: str) -> tuple[str, str, str]:
    """`repo[:tag][@sha256:…]` split into (repo, tag, digest), empties allowed."""
    head, _, digest = image.partition("@")
    if ":" in head.split("/")[-1]:
        repo, _, tag = head.rpartition(":")
    else:
        repo, tag = head, ""
    return repo, tag, digest


# A release tag: `v1.2.3` or `1.2.3`. A bare run of digits is a commit sha
# that happens to have no letters, never a version (gojira#187).
VERSION_TAG = re.compile(r"v?\d+(\.\d+)+")


def newest_first(tags: list[str]) -> list[str]:
    """The version-looking tags among `tags`, newest first: `v1.10.0` is newer
    than `v1.9.0` (numbers, not letters), and anything that is not a version
    (`latest`, a bare sha) is left out."""
    tags = [t for t in tags if VERSION_TAG.fullmatch(t)]
    tags.sort(key=lambda t: tuple(int(x) for x in re.findall(r"\d+", t)), reverse=True)
    return tags


def version_tags(crane: CraneClient, repo: str, limit: int = 20) -> list[str]:
    """The version-looking tags published at `repo`, newest first."""
    return newest_first(crane.tags(repo))[:limit]


@dataclass
class Clients:
    gojira: GojiraClient
    kubectl: KubectlClient
    github: GitHubClient
    cabal: CabalClient | None = None  # set once cabal is up and logged in
    crane: CraneClient | None = None  # resolves releases and copies images
    helm: HelmClient | None = None    # only for a stack file with a tool_gateway: block


@dataclass
class Options:
    stack_dir: Path                      # where generate: values are kept
    repo_root: Path                      # where app repos are checked out (for cluster objects)
    merge_setup_prs: bool = False        # also merge PRs of apps without auto_merge
    poll_seconds: float = 10.0
    pr_wait_seconds: float = 3600.0
    rollout_seconds: float = 900.0
    bootstrap_seconds: float = 300.0     # cabal's code is good for five minutes
    iam_settle_seconds: float = 60.0     # a new deploy identity is usable after about this
    agent_wait_seconds: float = 900.0    # an agent the room makes: compose, publish, deploy, hello
    token_ttl_days: int = 90
    yes: bool = False                    # upgrade: the data_mount backup gate was answered
    merge_pins: bool = False             # upgrade: merge the pin PR this run opens (the UI: the press is the review)
    say: Callable[[str], None] = print
    # What the run is waiting on right now, with how long: set on every poll of
    # every wait, cleared when the wait ends. The page shows it under the lines,
    # so a quiet run is never mistaken for a stuck one (the stranger: "nothing
    # changes, I don't know if it's doing anything"). The CLI ignores it.
    now: Callable[[str], None] = lambda text: None
    # Criterion 5: a `file:`/`template:` source whose file is absent pauses the run
    # until a person puts it there. on_pause may answer an Event that cuts the poll
    # short (the page's Done button); the CLI leaves both alone and polls.
    file_wait_seconds: float = 3600.0
    on_pause: Callable[[Path, str], threading.Event | None] = lambda path, why: None
    on_resume: Callable[[], None] = lambda: None
    # The four values the profile holds (stack.site) fill a `template:` file's
    # tokens beside {gojira_token}; {app_id} and {installation_id} come from the
    # env file's App and GitHub, read only when a template names them.
    values: dict[str, str] = field(default_factory=dict)
    env_file: Path | None = None


@dataclass
class Door:
    """What the operator opens when the install is done: the app's Service
    through a port-forward (`door:` in the stack file). The page starts the
    forward and links the URL; the command line prints the command."""
    app: str
    namespace: str
    local: int
    remote: int

    @property
    def url(self) -> str:
        return f"http://localhost:{self.local}"

    @property
    def command(self) -> str:
        return f"kubectl -n {self.namespace} port-forward svc/{self.app} {self.local}:{self.remote}"


@dataclass
class Report:
    done: list[str] = field(default_factory=list)
    waited_on: list[str] = field(default_factory=list)
    doors: list[Door] = field(default_factory=list)

    def note(self, line: str, say: Callable[[str], None]) -> None:
        self.done.append(line)
        say(f"  {line}")



def merge_contract(doc: dict[str, Any], contract: dict[str, Any]) -> None:
    """The stack file's `contract:` over the upstream's gojira.yaml, in place.

    A mapping merges one level deep (the upstream's `env` keeps what the
    contract does not name); anything else replaces. A key set to null
    REMOVES the upstream's key instead of writing `key: null`: Gojira's own
    render of the contract leaves an absent key out, so a null written here
    would differ from Gojira's copy and every later Install press would open
    one more setup pull request (the prod room's move off its volume,
    `data_mount: null`, 2026-12-03). The same inside a mapping: `identity:
    {gsa: null}` drops the upstream's account and keeps its roles.
    """
    for key, value in contract.items():
        if value is None:
            doc.pop(key, None)
        elif isinstance(value, dict) and isinstance(doc.get(key), dict):
            merged = {**doc[key], **{k: v for k, v in value.items() if v is not None}}
            for k in [k for k, v in value.items() if v is None]:
                merged.pop(k, None)
            doc[key] = merged
        elif isinstance(value, dict):
            doc[key] = {k: v for k, v in value.items() if v is not None}
        else:
            doc[key] = value

@dataclass
class ConfigChange:
    """What writing a config file again from its template would do to the one a
    running app holds: key names only, never a value."""
    text: str = ""                                        # the file to write; "" when nothing changes
    added: list[str] = field(default_factory=list)       # in the template, not in the app's file
    changed: list[str] = field(default_factory=list)     # in both, with another value
    kept: list[str] = field(default_factory=list)        # the template leaves these to the app's file
    extra: list[str] = field(default_factory=list)       # in the app's file only; kept as they are

    @property
    def differs(self) -> bool:
        return bool(self.text)


def _held(value: Any) -> bool:
    """A value the template does not carry: `<SOMETHING>`, left for a person or
    another tool to fill in the running file."""
    return isinstance(value, str) and len(value) > 2 and value.startswith("<") and value.endswith(">")


def config_change(live: str, wanted: str) -> ConfigChange:
    """`wanted` (a template, filled) against `live` (what the app holds). Both
    YAML mappings, as an app's config file is: the template's value wins for
    every key it names; a key it leaves as `<...>` keeps the running value; a
    key only the running file has is kept and named, so a setting someone
    added by hand is not lost. Anything else is compared as text."""
    try:
        have, want = yaml.safe_load(live), yaml.safe_load(wanted)
    except yaml.YAMLError:
        have = want = None
    if not isinstance(have, dict) or not isinstance(want, dict):
        if live.strip() == wanted.strip():
            return ConfigChange()
        return ConfigChange(text=wanted, changed=["the whole file"])
    out = ConfigChange(kept=sorted(k for k, v in want.items() if _held(v)),
                       extra=sorted(k for k in have if k not in want))
    missing = [k for k in out.kept if k not in have]
    if missing:
        raise ToolError(f"the template leaves {', '.join(missing)} to the running file, which has no value for "
                        f"{'it' if len(missing) == 1 else 'them'}")
    out.added = sorted(k for k in want if k not in have)
    out.changed = sorted(k for k in want if k in have and k not in out.kept and want[k] != have[k])
    if not out.added and not out.changed:
        return out
    if not out.kept and not out.extra:
        out.text = wanted                                  # the template as written, comments and all
        return out
    merged = {k: (have[k] if k in out.kept else v) for k, v in want.items()}
    merged.update({k: have[k] for k in out.extra})
    out.text = yaml.safe_dump(merged, sort_keys=False, default_flow_style=False, allow_unicode=True, width=1000)
    return out


def refuse_piece(stack: Stack, action: str, names: list[str]) -> None:
    """`tool-gateway` among the names: fine for install when the file has the
    block, and a sentence otherwise. The piece has no upgrade and no config of
    its own: its block names every version, and installing it again is both."""
    if TOOL_GATEWAY not in names:
        return
    if stack.tool_gateway is None:
        raise ToolError(f"the stack file has no tool_gateway: block, so there is no {TOOL_GATEWAY} to {action}")
    if action == "upgrade":
        raise ToolError(f"{TOOL_GATEWAY} is not upgraded with `stack upgrade`: change the versions in the "
                        f"tool_gateway: block, then run `stack install <file> {TOOL_GATEWAY}`")
    if action == "config":
        raise ToolError(f"{TOOL_GATEWAY} has no config file to write again: change the tool_gateway: block or "
                        f"its values file, then run `stack install <file> {TOOL_GATEWAY}`")


class Installer:
    def __init__(self, stack: Stack, clients: Clients, opts: Options):
        self.stack, self.c, self.o = stack, clients, opts
        self.report = Report()
        # the digest each deploy repo's image: line names after this run wrote
        # it (or kept it): what wait_rolled waits for
        self._pins: dict[str, str] = {}
        self._named: set[str] = set()

    # --- the whole run ------------------------------------------------------

    def install(self, names: list[str] | None = None) -> Report:
        """Every app in the file's order, or only the named ones (still in the
        file's order): adding one app to a live install must not rewrite the
        others' deploy repos from whatever their upstream clones hold today.
        The tool gateway, when the file has the block, goes in before the apps:
        on a run of the whole file, or when `tool-gateway` is among the names."""
        say = self.o.say
        names = names or []
        self._named = set(names)
        refuse_piece(self.stack, "install", names)
        unknown = sorted(set(names) - {a.name for a in self.stack.apps} - {TOOL_GATEWAY})
        if unknown:
            raise ToolError(f"not in the stack file: {', '.join(unknown)}")
        say("== cluster")
        self.register_cluster()
        if self.stack.tool_gateway is not None and (not names or TOOL_GATEWAY in names):
            say("== tool gateway")
            self.install_tool_gateway()
        for app in self.stack.apps:
            if names and app.name not in names:
                continue
            say(f"== {app.name}")
            self.install_app(app)
        # the doors: what the operator opens now that the run is done
        for app in self.stack.apps:
            if app.door and (not names or app.name in names):
                local, remote = app.door_ports
                door = Door(app.name, app.namespace, local, remote)
                self.report.doors.append(door)
                self.report.note(f"{app.name}: open it at {door.url} after `{door.command}`", say)
        return self.report

    # --- cluster ------------------------------------------------------------

    def register_cluster(self) -> None:
        cl = self.stack.cluster
        if any(c["name"] == cl.name for c in self.c.gojira.clusters()):
            self.report.note(f"cluster {cl.name} registered", self.o.say)
            return
        self.c.gojira.register_cluster(cl.name, cl.gcp_project, cl.location, cl.gke_cluster, cl.ar_repo)
        self.report.note(f"cluster {cl.name} registered (new)", self.o.say)

    # --- the tool gateway: not an app ----------------------------------------

    def install_tool_gateway(self) -> None:
        """The stack file's `tool_gateway:` block, in its order: each image
        copied into the install's registry by digest, each chart installed
        with helm, the folder of objects applied, then the pods of the
        `wait_for` namespace ready. Safe to run again: an image already there
        is not copied, and helm and kubectl apply change only what differs.
        A changed block run again is the upgrade."""
        gw = self.stack.tool_gateway
        if gw is None:
            raise ToolError("the stack file has no tool_gateway: block")
        say, who = self.o.say, "tool gateway"
        if self.c.helm is None:
            raise ToolError(f"{who}: its charts are installed with helm, and none is configured")
        if gw.images and self.c.crane is None:
            raise ToolError(f"{who}: its images are copied with crane, and none is configured")
        for image in gw.images:
            assert self.c.crane is not None
            dst, want = f"{self.stack.cluster.ar_repo}/{image.to}", image.digest
            try:
                have = self.c.crane.digest(dst)
            except ToolError:
                have = ""            # not in the install's registry yet
            if have == want:
                self.report.note(f"{who}: {image.to} is in the install registry ({want[:19]}…)", say)
                continue
            self.o.now(f"{who}: copying {image.to} into the install registry")
            self.c.crane.copy(image.source, dst)
            self.o.now("")
            got = self.c.crane.digest(dst)
            if got != want:
                raise ToolError(f"{who}: {dst} holds {got[:19]}… after the copy, and the stack file names "
                                f"{want[:19]}…")
            self.report.note(f"{who}: copied {image.to} into the install registry ({want[:19]}…)", say)
        for chart in gw.charts:
            values = self._gateway_values(chart.values) if chart.values else None
            self.o.now(f"{who}: helm is installing {chart.release} {chart.version} and waits until it is ready")
            try:
                self.c.helm.upgrade_install(chart.release, chart.chart, chart.version, gw.namespace, values)
            except ToolError as exc:
                raise ToolError(f"{who}: chart {chart.release}: {exc}") from None
            finally:
                self.o.now("")
                if values:
                    os.unlink(values)
            self.report.note(f"{who}: chart {chart.release} {chart.version} is installed in {gw.namespace}"
                             + (f" (values from {chart.values})" if chart.values else ""), say)
        if gw.objects:
            folder = self._beside_stack(gw.objects)
            if not folder.is_dir():
                raise ToolError(f"{who}: the objects folder {gw.objects} is not at {folder}")
            out = self.c.kubectl.apply_file(str(folder))
            count = len([ln for ln in out.splitlines() if ln.strip()])
            self.report.note(f"{who}: applied {gw.objects}" + (f" ({count} objects)" if count else ""), say)
        if gw.wait_for:
            self.wait_pods(gw.wait_for, who)

    def _beside_stack(self, rel: str) -> Path:
        """A path the stack file names, relative to the stack file."""
        p = Path(rel).expanduser()
        return p if p.is_absolute() else self.o.stack_dir / p

    def _gateway_values(self, rel: str) -> str:
        """A chart's values file with `{org}`, `{project}`, `{region}` and
        `{cluster}` filled, written to a temp file only this user can read;
        the caller removes it. A token with no value stops the run and names
        it. Nothing from the file is said."""
        from stack.site import fill

        path = self._beside_stack(rel)
        if not path.is_file():
            raise ToolError(f"tool gateway: the values file {rel} is not at {path}")
        try:
            text = fill(path.read_text(), self.o.values, allow=())
        except ValueError as exc:
            raise ToolError(f"tool gateway: {rel}: {exc}") from None
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
            f.write(text)
        return f.name

    # --- one app ------------------------------------------------------------

    def install_app(self, app: App) -> AppRow:
        # fresh: the app was not fully up before this run, so its setup (step 10) is
        # owed — no pods yet, or a pod a failed earlier run left not ready
        fresh = False
        if app.setup:
            ready, total = self.c.kubectl.pods_ready(app.namespace)
            fresh = not (total and ready == total)
        if app.from_contract:
            return self.install_from_contract(app, fresh)
        changed = self.ensure_deploy_repo(app) if app.deploy_repo else 0
        self.apply_cluster_objects(app)
        row = self.connect(app, contract_changed=bool(changed), asked=app.name in self._named)
        row = self.wait_provisioned(row)
        if row.status == FAILED:
            # The first minute after an install is eventually consistent on
            # Google's side (a WIF provider resurrected by terraform, an IAM
            # policy another provision just wrote: tenishai/gojira#117, #107).
            # One more try after the settle time, then it is a real failure.
            self.o.say(f"  {app.name}: provision failed; trying once more in "
                       f"{self.o.iam_settle_seconds:.0f}s")
            time.sleep(self.o.iam_settle_seconds)
            self.c.gojira.provision(row.id)
            row = self.wait_provisioned(self.c.gojira.app(row.id))
            if row.status == FAILED:
                raise ToolError(f"{app.name}: provision failed twice; see {self.app_page(row)}")
            self.report.note(f"{app.name}: provisioned on the second try", self.o.say)
        self.apply_configmaps(app)
        self.apply_secrets(app)
        row = self.settle_setup_pr(app, row)
        self.ensure_deployed(app, row)
        self.wait_ready(app)
        if app.deploy_repo:
            # The run the merged setup PR (or the reconnect) starts is not the
            # receipt: the 2026-11-10 kobo memory change said done while the old
            # pods were still up. Done is the deployment running the image the
            # stack file pins; a post-merge run that fails is a stop with the
            # Actions URL. So the run's state is marked when the roll watch
            # begins: a failure that arrives after it is the stop.
            self.wait_rolled(app, self._pinned_digest(app))
        if app.bootstrap == "cabal":
            if self.tokens_still_needed(app):
                self.bootstrap_cabal(app)
            else:
                self.report.note(f"{app.name}: no tokens left to mint, bootstrap skipped", self.o.say)
        self.run_setup(app, fresh=fresh)
        self.seed_agents(app, fresh=fresh)
        return row

    def install_from_contract(self, app: App, fresh: bool) -> AppRow:
        """An image app with no repository (gojira#198): the namespace, the
        cluster objects, configmaps and Secrets first, since Gojira's deploy
        step rolls the pods and waits for them to be ready; then the contract
        and the app's own base files to Gojira, which copies the image and
        applies it. Done is the provision active (the roll is inside it) and
        the pods ready. No repository, no setup PR, no Actions run to watch."""
        self.c.kubectl.ensure_namespace(app.namespace)
        self.apply_cluster_objects(app)
        # Secrets before configmaps: a changed configmap restarts a running app
        # and waits for it, and that pod must find its Secrets.
        self.apply_secrets(app)
        self.apply_configmaps(app)
        row = self.connect_contract(app)
        row = self.wait_provisioned(row)
        if row.status == FAILED:
            self.o.say(f"  {app.name}: provision failed; trying once more in "
                       f"{self.o.iam_settle_seconds:.0f}s")
            time.sleep(self.o.iam_settle_seconds)
            self.c.gojira.provision(row.id)
            row = self.wait_provisioned(self.c.gojira.app(row.id))
            if row.status == FAILED:
                raise ToolError(f"{app.name}: provision failed twice; see {self.app_page(row)}")
            self.report.note(f"{app.name}: provisioned on the second try", self.o.say)
        self.wait_ready(app)
        if app.bootstrap == "cabal":
            if self.tokens_still_needed(app):
                self.bootstrap_cabal(app)
            else:
                self.report.note(f"{app.name}: no tokens left to mint, bootstrap skipped", self.o.say)
        self.run_setup(app, fresh=fresh)
        self.seed_agents(app, fresh=fresh)
        return row

    def contract_for(self, app: App, existing: str = "") -> tuple[str, dict[str, str]]:
        """What Gojira is sent for an app without a repository: the contract
        the installer would write into a deploy repo (`existing` is the one
        Gojira holds now, whose pin a press on its page may have moved), and
        the upstream's own k8s/base files beside it with the install's
        `base_files:`. Files Gojira generated itself (its header) and the
        kustomization are left out: Gojira renders those again."""
        files = self.deploy_repo_files(app, existing)
        base = {}
        for path, text in files.items():
            if not path.startswith("k8s/base/"):
                continue
            name = path[len("k8s/base/"):]
            if name == "kustomization.yaml" or text.lstrip().startswith("# Generated by Gojira"):
                continue
            base[name] = text
        return files["gojira.yaml"], base

    def connect_contract(self, app: App) -> AppRow:
        """Connected already: a contract or base files that changed go to
        Gojira (which provisions); an app that failed, or was asked for by
        name, is provisioned again. Not connected: the contract is sent."""
        for row in self.c.gojira.apps():
            if row.name != app.name:
                continue
            held, held_files = self.c.gojira.contract_of(row.id)
            contract, base = self.contract_for(app, held)
            self.report.note(f"{app.name}: connected (app {row.id}, {row.status}, no repository)", self.o.say)
            if contract != held or base != held_files:
                self.c.gojira.set_contract(row.id, contract, base)
                self.report.note(f"{app.name}: new contract sent (Gojira provisions it)", self.o.say)
                return self.c.gojira.app(row.id)
            if row.status == FAILED or app.name in self._named:
                self.c.gojira.provision(row.id)
                why = "it had failed" if row.status == FAILED else "asked for by name"
                self.report.note(f"{app.name}: provision pressed again ({why})", self.o.say)
                return self.c.gojira.app(row.id)
            return row
        contract, base = self.contract_for(app)
        row = self.c.gojira.connect_contract(app.name, contract, base, app.environment, app.namespace)
        self.report.note(f"{app.name}: connected (app {row.id}, new, no repository"
                         + (f", {len(base)} base files" if base else "") + ")", self.o.say)
        return row

    def run_setup(self, app: App, *, fresh: bool) -> None:
        """Step 10: the app's `setup:` command in its pod, once the pods are
        ready; then a restart when the file says so, and the pods again. It
        runs when the app was not fully up before the run (a fresh install, or
        a run that failed before it got here) and when the app is asked for by
        name; a rerun of the whole file on a live stack skips it (the command is
        idempotent, but a restart on every rerun is not nothing). What the
        command prints is shown, its last lines; a non-zero exit stops the run
        with them."""
        if app.setup is None:
            return
        if not fresh and app.name not in self._named:
            self.report.note(f"{app.name}: setup skipped (already running; name {app.name} to run it again)",
                             self.o.say)
            return
        args = shlex.split(app.setup.run)
        self.o.say(f"  {app.name}: running `{app.setup.run}` in the pod")
        self.o.now(f"{app.name}: its setup command is running in the pod (`{app.setup.run}`)")
        try:
            out = self.c.kubectl.exec(app.namespace, app.name, args)
        except ToolError as exc:
            raise ToolError(f"{app.name}: `{app.setup.run}` failed: {exc}") from None
        for ln in [x for x in out.splitlines() if x.strip()][-8:]:
            self.o.say(f"    {ln.strip()}")
        self.o.now("")
        self.report.note(f"{app.name}: setup ran (`{app.setup.run}`)", self.o.say)
        if app.setup.restart:
            self.c.kubectl.restart(app.namespace, app.name)
            self.report.note(f"{app.name}: restarted to read what setup made", self.o.say)
            self.wait_ready(app)

    def seed_agents(self, app: App, *, fresh: bool) -> None:
        """Step 11: the agents the file asks the app to make (`agents:`), each
        through the app's own API from inside its pod, then waited for until it
        runs or the app says why it did not. Same rule as setup for when it runs:
        a fresh install, a run that failed before it got here, or the app asked
        for by name. An agent the app already has is left as it is."""
        if not app.agents:
            return
        if not fresh and app.name not in self._named:
            self.report.note(f"{app.name}: its agents are kept as they are (name {app.name} to ask again)",
                             self.o.say)
            return
        for agent in app.agents:
            self.o.say(f"  {app.name}: asking it to make the agent {agent.name}")
            self.o.now(f"{app.name}: making the agent {agent.name}")
            try:
                out = self.c.kubectl.exec(app.namespace, app.name, seed.create_command(app.api_in_pod, agent))
            except ToolError as exc:
                raise ToolError(f"{app.name}: could not ask for the agent {agent.name}: {exc}") from None
            made = seed.read_create(agent.name, out)
            if made.exists:
                self.report.note(f"{app.name}: the agent {agent.name} is already there", self.o.say)
                continue
            if made.refused:
                raise ToolError(f"{app.name} would not make the agent {agent.name}: {made.refused}")
            self._wait_agent(app, agent.name)

    def _wait_agent(self, app: App, name: str) -> None:
        deadline = time.monotonic() + self.o.agent_wait_seconds
        seen: dict[str, str] = {}
        while True:
            try:
                out = self.c.kubectl.exec(app.namespace, app.name, seed.status_command(app.api_in_pod, name))
            except ToolError as exc:
                raise ToolError(f"{app.name}: could not read how the agent {name} is doing: {exc}") from None
            state = seed.read_status(name, out)
            for label, status in state.steps:
                if seen.get(label) != status and status != "pending":
                    seen[label] = status
                    self.o.say(f"    {name}: {label}: {seed.STEP_WORDS.get(status, status)}")
            self.o.now(f"{app.name}: making the agent {name} ({state.doing or state.status})")
            if state.status == "ready":
                self.o.now("")
                self.report.note(f"{app.name}: the agent {name} is up; talk to it in the room", self.o.say)
                return
            if state.status == "failed":
                raise ToolError(f"{app.name}: the agent {name} did not come up: {state.failure}")
            if time.monotonic() > deadline:
                raise ToolError(f"{app.name}: the agent {name} is still being made after "
                                f"{self.o.agent_wait_seconds:.0f}s ({state.doing or state.status}); "
                                f"see it in the room")
            time.sleep(self.o.poll_seconds)

    def tokens_still_needed(self, cabal_app: App) -> bool:
        """A rerun on a live stack has every token Secret already; the
        bootstrap code is printed only at startup, so don't go looking."""
        after = self.stack.apps[self.stack.apps.index(cabal_app) + 1:]
        for app in after:
            for name, keys in app.secrets.items():
                if any(s.kind == "cabal-token" for s in keys.values()) \
                        and not self.c.kubectl.secret_exists(app.namespace, name):
                    return True
        return False

    def apply_cluster_objects(self, app: App) -> None:
        for rel in app.cluster_objects:
            path = self.o.repo_root / app.repo.split("/")[1] / rel
            if path.is_file():
                out = self.c.kubectl.apply_file(str(path))
            else:
                # No clone under --repos: the file as it is on the upstream's default
                # branch. A stranger clones nothing.
                try:
                    text = self.c.github.read_file(app.repo, rel)
                except ToolError as exc:
                    raise ToolError(f"{app.name}: cluster object {rel} is neither at {path} nor on "
                                    f"GitHub ({exc})") from None
                with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
                    f.write(text)
                try:
                    out = self.c.kubectl.apply_file(f.name)
                finally:
                    os.unlink(f.name)
            self.report.note(f"{app.name}: applied {rel} ({out.split()[-1] if out else 'ok'})", self.o.say)

    def ensure_deploy_repo(self, app: App) -> int:
        """The repo Gojira connects when the app is a published image: created
        if missing, holding exactly a gojira.yaml that names the image and the
        k8s/base the upstream keeps. Idempotent: identical content pushes
        nothing. The upstream's build_args, arch and node_selector are left
        behind (there is no build, and the platform's arch is the install's);
        `contract:` from the stack file is merged last."""
        existing = ""
        if self.c.github.repo_exists(app.deploy_repo):
            try:
                existing = self.c.github.read_file(app.deploy_repo, "gojira.yaml")
            except ToolError:
                existing = ""
        files = self.deploy_repo_files(app, existing)
        if not self.c.github.repo_exists(app.deploy_repo):
            self.c.github.create_repo(app.deploy_repo)
            self.report.note(f"{app.name}: created deploy repo {app.deploy_repo}", self.o.say)
        else:
            # A k8s/base file the repo already has is Gojira's now: its setup PR
            # rewrites what it owns there (node placement, probes, resources), and
            # copying the upstream's copy back would undo that on every press and
            # provision again (the stranger run: an arm64 selector in every
            # upstream, stripped by Gojira, re-imposed by the installer, forever).
            # gojira.yaml is the installer's and is kept current; a base file the
            # repo lacks is added.
            try:
                present = set(self.c.github.list_dir(app.deploy_repo, "k8s/base"))
            except ToolError:
                present = set()
            files = {p: t for p, t in files.items()
                     if not (p.startswith("k8s/base/") and p[len("k8s/base/"):] in present)}
        changed = self.c.github.push_files(app.deploy_repo, files, f"deploy {app.image}")
        self.report.note(f"{app.name}: deploy repo {app.deploy_repo} "
                         + (f"updated ({changed} files)" if changed else "current"), self.o.say)
        return changed

    def deploy_repo_files(self, app: App, existing: str = "") -> dict[str, str]:
        """The deploy repo's files; `existing` is its gojira.yaml as it is now
        (empty on a fresh repo), whose image: line may be the one to keep."""
        upstream = self.o.repo_root / app.repo.split("/")[1]
        base = upstream / "k8s" / "base"
        if base.is_dir():
            base_files = {q.name: q.read_text() for q in sorted(base.iterdir()) if q.is_file()}
            contract_text = (upstream / "gojira.yaml").read_text() if (upstream / "gojira.yaml").is_file() else ""
        else:
            # No clone under --repos: the upstream's k8s/base and gojira.yaml as they
            # are on its default branch. A stranger clones nothing.
            try:
                names = self.c.github.list_dir(app.repo, "k8s/base")
            except ToolError as exc:
                raise ToolError(f"{app.name}: {app.repo} has no k8s/base: none at {base}, and GitHub "
                                f"says: {exc}") from None
            base_files = {n: self.c.github.read_file(app.repo, f"k8s/base/{n}") for n in sorted(names)}
            try:
                contract_text = self.c.github.read_file(app.repo, "gojira.yaml")
            except ToolError:
                contract_text = ""
            self.report.note(f"{app.name}: k8s/base read from {app.repo} on GitHub (no clone under "
                             f"{self.o.repo_root})", self.o.say)
        doc: dict[str, Any] = yaml.safe_load(contract_text) or {} if contract_text else {}
        for key in ("app", "class", "image", "releases", "environments", "cluster", "namespace",
                    "build_args", "arch", "node_selector"):
            doc.pop(key, None)
        # An adopted account (identity.gsa) lives in the upstream's own project;
        # this install cannot adopt it (litellm on 2026-10-22: PERMISSION_DENIED
        # listing accounts in another project). Keep the roles, drop the account;
        # `contract:` may name one of this install's own.
        if isinstance(doc.get("identity"), dict):
            doc["identity"].pop("gsa", None)
            if not doc["identity"]:
                doc.pop("identity")
        # releases: (gojira#182) told to Gojira once, so its app page lists the
        # releases above the running one and a press there copies and pins
        # without this installer. The image: line is decided below, as text.
        doc = {"app": app.name, "class": app.workload_class, "image": app.image,
               **({"releases": app.releases} if app.releases else {}),
               "environments": [{"name": app.environment, "cluster": self.stack.cluster.name,
                                 "namespace": app.namespace}], **doc}
        merge_contract(doc, app.contract)
        where = ("Gojira holds it" if app.from_contract else "this repo holds what the deploy needs")
        text = ("# Deploy contract written by the stack installer: the image is published upstream;\n"
                f"# {where}. Change the stack file, not this file;\n"
                "# the image: line is the one line that is not the stack file's: Gojira's app page\n"
                "# moves it (an upgrade), and an Install press keeps what it finds.\n"
                + yaml.safe_dump(doc, sort_keys=False))
        line = self.image_line(app, existing)
        files = {"gojira.yaml": IMAGE_LINE.sub(line.replace("\\", "\\\\"), text, count=1)}
        for name, text in base_files.items():
            files[f"k8s/base/{name}"] = text
        if app.base_files:
            self._add_base_files(app, files)
        return files

    def image_line(self, app: App, existing: str) -> str:
        """The deploy repo's `image:` line. The stack file carries no version:
        a pin already in the repo is kept word for word (a press on Gojira's
        page is the newer decision, and an Install press must not roll it
        back); a fresh repo gets the release at `releases:` — `version:`, else
        the newest — resolved and copied in. The old shape, a tag or digest on
        `image:`, is written as it is, as it always was."""
        m = IMAGE_LINE.search(existing) if existing else None
        if m is not None and not app.pinned:
            kept = DIGEST.search(m.group(0))
            self._pins[app.name] = kept.group(1) if kept else ""
            note = m.group(0).split("#", 1)[1].strip() if "#" in m.group(0) else ""
            where = "the deploy repo's" if app.deploy_repo else "Gojira's contract's"
            self.report.note(f"{app.name}: {where} pin is kept" + (f" ({note})" if note else ""),
                             self.o.say)
            return m.group(0)
        if app.carries_version or not app.releases:
            self._pins[app.name] = ref_parts(app.image)[2]
            return f"image: {app.image}"
        tag, digest = self.resolve_release(app)
        self._pins[app.name] = digest
        repo = ref_parts(app.image)[0]
        who = "pinned by the stack file" if app.version else "the newest release when the stack installer wrote this"
        return f"image: {repo}:{tag}@{digest}   # {tag}, {who}"

    def resolve_release(self, app: App, tag: str = "") -> tuple[str, str]:
        """The release to deploy, (tag, digest): `tag` when given (a press),
        else `version:`, else the newest version tag at `releases:`. Its digest
        is read at `releases:` and the image copied into the install registry
        (crane) when `image:` is another repo and does not hold it yet. A
        file that pins a digest must agree with it: a tag that moved is a stop."""
        if self.c.crane is None:
            raise ToolError(f"{app.name}: resolving a release needs crane, and none is configured")
        repo, _, pinned = ref_parts(app.image)
        tag = tag or app.version
        if not tag and pinned:
            # the old shape pinned by digest alone: the file's want is that digest
            return "", self.c.crane.digest(f"{repo}@{pinned}")
        if not tag and not app.releases:
            raise ToolError(f"{app.name}: image: {app.image} names no tag and the app no releases:")
        if not tag:
            tags = version_tags(self.c.crane, app.releases, 1)
            if not tags:
                raise ToolError(f"{app.name}: no version tags at {app.releases}")
            tag = tags[0]
        src = f"{app.releases}:{tag}" if app.releases else f"{repo}:{tag}"
        digest = self.c.crane.digest(src)   # a tag that isn't published stops here
        if pinned and digest != pinned:
            raise ToolError(f"{app.name}: {src} resolves to {digest[:19]}… but the stack file pins "
                            f"{pinned[:19]}… — the tag moved, or the pin is stale")
        dst = f"{repo}:{tag}"
        if dst != src:
            try:
                have = self.c.crane.digest(dst)
            except ToolError:
                have = ""
            if have != digest:
                self.c.crane.copy(src, dst)
                self.report.note(f"{app.name}: copied {src} into the install registry", self.o.say)
        return tag, digest

    def _add_base_files(self, app: App, files: dict[str, str]) -> None:
        """The install's own files beside the upstream's, each listed in the
        base kustomization: Gojira keeps only the resources a kustomization
        already names (preserve_resources), so a file that isn't listed would
        sit in the repo and leave the build."""
        names = []
        for rel in app.base_files:
            src = Path(rel).expanduser()
            src = src if src.is_absolute() else self.o.stack_dir / src
            if not src.is_file():
                raise ToolError(f"{app.name}: base file {rel} not found at {src}")
            key = f"k8s/base/{src.name}"
            if key in files:
                raise ToolError(f"{app.name}: base file {src.name} would replace {app.repo}'s own; rename it")
            files[key] = src.read_text()
            names.append(src.name)
        kust_key = "k8s/base/kustomization.yaml"
        if kust_key in files:
            doc = yaml.safe_load(files[kust_key]) or {}
        else:
            doc = {"apiVersion": "kustomize.config.k8s.io/v1beta1", "kind": "Kustomization",
                   "resources": sorted(k.split("/")[-1] for k in files
                                       if k.startswith("k8s/base/") and k.endswith((".yaml", ".yml"))
                                       and k.split("/")[-1] not in names)}
        resources = list(doc.get("resources") or [])
        doc["resources"] = resources + [n for n in names if n not in resources]
        files[kust_key] = yaml.safe_dump(doc, sort_keys=False)

    def connect(self, app: App, contract_changed: bool = False, asked: bool = False) -> AppRow:
        """An app already connected is provisioned again when it failed, or when
        this run changed its deploy repo: the push's own CI fails the contract
        check by design, and only a provision regenerates what deploys."""
        for row in self.c.gojira.apps():
            if row.name == app.name:
                self.report.note(f"{app.name}: connected (app {row.id}, {row.status})", self.o.say)
                # An app asked for by name is converged, not just found: its
                # contract may have gained what only a provision acts on (an
                # identity: line already on the repo, 2026-11-09), and Gojira's
                # contract-reading steps re-decide on every provision.
                if row.status == FAILED or contract_changed or asked:
                    self.c.gojira.provision(row.id)
                    why = ("deploy repo changed" if contract_changed
                           else "it had failed" if row.status == FAILED else "asked for by name")
                    self.report.note(f"{app.name}: provision pressed again ({why})", self.o.say)
                    return self.c.gojira.app(row.id)
                return row
        auto = app.auto_merge_setup_pr or self.o.merge_setup_prs
        row = self.c.gojira.connect(app.name, app.connected_repo, app.workload_class, app.environment,
                                    app.namespace, auto)
        self.report.note(f"{app.name}: connected (app {row.id}, new)", self.o.say)
        return row

    def _waiting(self, text: str, since: float) -> None:
        """Tell the run what it waits on and for how long (Options.now)."""
        s = int(time.monotonic() - since)
        self.o.now(f"{text} (for {s // 60} min {s % 60} s)" if s >= 60 else f"{text} (for {s} s)")

    def wait_provisioned(self, row: AppRow) -> AppRow:
        since = time.monotonic()
        deadline = since + self.o.rollout_seconds
        while row.status not in (ACTIVE, AWAITING_PR, FAILED):
            self._waiting(f"{row.name}: Gojira is provisioning it (status {row.status})", since)
            if time.monotonic() > deadline:
                raise ToolError(f"{row.name}: still {row.status} after {self.o.rollout_seconds:.0f}s")
            time.sleep(self.o.poll_seconds)
            row = self.c.gojira.app(row.id)
        self.o.now("")
        return row

    def apply_configmaps(self, app: App) -> None:
        """Each configmap the stack file names: created when absent, updated when
        a key's value differs from what the file now says (and the app restarted
        to read it, when it is running), left alone when equal. Configmaps carry
        no secrets, so comparing them is plain reading."""
        for name, keys in app.configmaps.items():
            data = {k: self.resolve(app, s, f"configmap {name}/{k}") for k, s in keys.items()}
            if self.c.kubectl.configmap_exists(app.namespace, name):
                # configmap_value trims what it reads; compare trimmed, or a file's
                # final newline is a change on every rerun.
                changed = [k for k, v in data.items()
                           if self.c.kubectl.configmap_value(app.namespace, name, k) != v.strip()]
                if not changed:
                    self.report.note(f"{app.name}: configmap {name} exists", self.o.say)
                    continue
                self.c.kubectl.apply_configmap(app.namespace, name, data)
                self.report.note(f"{app.name}: configmap {name} updated ({', '.join(changed)})", self.o.say)
                _, total = self.c.kubectl.pods_ready(app.namespace)
                if total:
                    self.c.kubectl.restart(app.namespace, app.name)
                    self.report.note(f"{app.name}: restarted to read configmap {name}", self.o.say)
                continue
            self.c.kubectl.apply_configmap(app.namespace, name, data)
            self.report.note(f"{app.name}: configmap {name} created", self.o.say)

    def apply_secrets(self, app: App) -> None:
        for name, keys in app.secrets.items():
            if self.c.kubectl.secret_exists(app.namespace, name):
                self.report.note(f"{app.name}: secret {name} exists", self.o.say)
                continue
            data = {k: self.resolve(app, s, f"secret {name}/{k}") for k, s in keys.items()}
            self.c.kubectl.apply_secret(app.namespace, name, data)
            del data
            self.report.note(f"{app.name}: secret {name} created ({', '.join(keys)})", self.o.say)

    # --- config: an app's config file, written again from its template --------

    def config(self, names: list[str] | None = None, write: bool = False) -> Report:
        """`stack config`: for each app (or the named ones), every Secret key the
        stack file fills from a `template:` is filled again and compared with
        what the running app holds. Without `write` the run only says which
        keys would change. With it, a file that differs is written and the app
        restarted to read it. `install` never does this: it leaves a Secret
        that exists alone, so a setting changed in the template reached a
        running install only by hand."""
        names = names or []
        refuse_piece(self.stack, "config", names)
        unknown = sorted(set(names) - {a.name for a in self.stack.apps})
        if unknown:
            raise ToolError(f"not in the stack file: {', '.join(unknown)}")
        for app in self.stack.apps:
            if names and app.name not in names:
                continue
            self.config_app(app, write)
        return self.report

    def config_app(self, app: App, write: bool) -> None:
        say, k = self.o.say, self.c.kubectl
        for name, keys in app.secrets.items():
            templated = [key for key, s in keys.items() if s.kind == "template"]
            if not templated:
                continue
            if not k.secret_exists(app.namespace, name):
                self.report.note(f"{app.name}: secret {name} is not there yet; install makes it", say)
                continue
            # Every key the file names goes back in one write: the ones not from a
            # template as the app holds them, so only a template's file can change.
            data = {key: k.secret_value(app.namespace, name, key) for key in keys}
            differs = []
            for key in templated:
                label = f"secret {name}/{key}"
                try:
                    change = config_change(data[key], self.resolve(app, keys[key], label))
                except ToolError as exc:
                    raise ToolError(f"{app.name}: {label}: {exc}") from None
                for word, found in (("kept from the running file", change.kept),
                                    ("only in the running file, kept", change.extra)):
                    if found:
                        say(f"  {app.name}: {label}: {word}: {', '.join(found)}")
                if not change.differs:
                    self.report.note(f"{app.name}: {label} matches its template", say)
                    continue
                what = "; ".join(f"{word}: {', '.join(found)}" for word, found in
                                 (("new", change.added), ("changed", change.changed)) if found)
                differs.append(f"{key} ({what})")
                data[key] = change.text
            if not differs:
                del data
                continue
            if not write:
                del data
                self.report.note(f"{app.name}: secret {name} would change: {'; '.join(differs)}. "
                                 "Nothing written (--write writes it and restarts the app)", say)
                continue
            k.apply_secret(app.namespace, name, data)
            del data
            self.report.note(f"{app.name}: secret {name} written: {'; '.join(differs)}", say)
            _, total = k.pods_ready(app.namespace)
            if total:
                k.restart(app.namespace, app.name)
                self.report.note(f"{app.name}: restarted to read secret {name}", say)
                self.wait_ready(app)

    def app_page(self, row: AppRow) -> str:
        """Where a person reads what Gojira did to this app: its page, when the
        client knows its address; else just the words."""
        base = self.c.gojira.url
        return f"{base}/apps/{row.id}" if base else f"the app's page on Gojira (app {row.id})"

    def try_merge(self, app: App, url: str) -> bool:
        """Merge the setup PR ourselves (the press is the review). False when
        GitHub's rules on the repo refused it — a required review or check is a
        person's merge now, not a stop; anything else from gh is a stop."""
        try:
            self.c.github.merge_pr(url)
        except ToolError as exc:
            if not merge_refused(exc):
                raise
            return False
        self.report.note(f"{app.name}: merged {url}", self.o.say)
        return True

    def settle_setup_pr(self, app: App, row: AppRow) -> AppRow:
        if row.status != AWAITING_PR:
            return row
        url = row.setup_pr_url
        state = self.c.github.pr_state(url) if url else "unknown"
        auto = app.auto_merge_setup_pr or self.o.merge_setup_prs
        if state == "open" and auto:
            if self.try_merge(app, url):
                state = "merged"
            else:
                # The repo's rules want a review before this PR can merge. Say
                # exactly that, with the link, and wait: every poll below tries
                # the merge again, so the approval alone lets the install go on.
                self.o.say(f"  {app.name}: GitHub's rules on the repo want a review before {url} "
                           f"can merge; approve it and the install continues")
        if state == "open":
            if not auto:
                self.o.say(f"  {app.name}: waiting for someone to merge {url}")
            self.report.waited_on.append(url)
            since = time.monotonic()
            deadline = since + self.o.pr_wait_seconds
            while state == "open":
                self._waiting(f"{app.name}: waiting for {url} to merge", since)
                if time.monotonic() > deadline:
                    raise ToolError(f"{app.name}: {url} still open after {self.o.pr_wait_seconds:.0f}s")
                time.sleep(self.o.poll_seconds)
                state = self.c.github.pr_state(url)
                if state == "open" and auto and self.try_merge(app, url):
                    state = "merged"
            self.o.now("")
        if state == "merged":
            row = self.c.gojira.sync(row.id)
            self.report.note(f"{app.name}: setup PR merged, synced ({row.status})", self.o.say)
            return row
        raise ToolError(f"{app.name}: setup PR {url} is {state}; reopen it or press Provision again")

    def ensure_deployed(self, app: App, row: AppRow) -> None:
        """A reconnect that matched the repo comes back active with nothing
        running (tenishai/gojira#75): dispatch the workflow ourselves, and
        watch it. A deploy identity made seconds ago is not yet usable
        (Google IAM propagates in about a minute: the first stranger run
        failed on "unable to acquire impersonated credentials"), so a failed
        first run is dispatched once more after the settle time."""
        _, total = self.c.kubectl.pods_ready(app.namespace)
        status, conclusion = self.c.github.last_run(app.connected_repo, WORKFLOW)
        if total and conclusion != "failure":
            return
        if status not in ("queued", "in_progress"):
            # Pods present but the last deploy failed: a provision that changed
            # a platform fact (a repo variable, say) and no file leaves the
            # workflow unrun, and what runs is still the old shape (2026-11-09).
            why = "namespace was empty" if not total else "the last deploy had failed"
            self.c.github.dispatch(app.connected_repo, WORKFLOW)
            self.report.note(f"{app.name}: deploy dispatched ({why})", self.o.say)
        else:
            self.report.note(f"{app.name}: deploy already running", self.o.say)
        if self.wait_run(app) == "success":
            return
        self.o.say(f"  {app.name}: the deploy failed; a fresh identity takes about a minute "
                   f"to be usable, trying once more in {self.o.iam_settle_seconds:.0f}s")
        time.sleep(self.o.iam_settle_seconds)
        self.c.github.dispatch(app.connected_repo, WORKFLOW)
        self.report.note(f"{app.name}: deploy dispatched again", self.o.say)
        if self.wait_run(app) != "success":
            raise ToolError(f"{app.name}: the deploy failed twice; read the latest {WORKFLOW} run on "
                            f"https://github.com/{app.connected_repo}/actions")

    def wait_run(self, app: App) -> str:
        """The conclusion of the latest workflow run once it completes."""
        since = time.monotonic()
        deadline = since + self.o.rollout_seconds
        time.sleep(min(self.o.poll_seconds, 5))  # the dispatch takes a moment to appear
        while True:
            status, conclusion = self.c.github.last_run(app.connected_repo, WORKFLOW)
            if status == "completed":
                self.o.now("")
                return conclusion
            self._waiting(f"{app.name}: the deploy run on GitHub is {status}: "
                          f"https://github.com/{app.connected_repo}/actions", since)
            if time.monotonic() > deadline:
                raise ToolError(f"{app.name}: the deploy is still {status} after "
                                f"{self.o.rollout_seconds:.0f}s")
            time.sleep(self.o.poll_seconds)

    def wait_ready(self, app: App) -> None:
        self.wait_pods(app.namespace, app.name)

    def wait_pods(self, namespace: str, who: str) -> None:
        """Until every pod in `namespace` is ready, and there is at least one;
        `who` is the name the lines carry (an app, or the tool gateway)."""
        since = time.monotonic()
        deadline = since + self.o.rollout_seconds
        while True:
            ready, total = self.c.kubectl.pods_ready(namespace)
            if total and ready == total:
                self.o.now("")
                self.report.note(f"{who}: {ready}/{total} pods ready", self.o.say)
                return
            self._waiting(f"{who}: {ready}/{total} pods ready", since)
            if time.monotonic() > deadline:
                raise ToolError(f"{who}: {ready}/{total} pods ready after {self.o.rollout_seconds:.0f}s")
            time.sleep(self.o.poll_seconds)

    def bootstrap_cabal(self, app: App) -> None:
        """cabal prints a one-time operator code at startup, good for five
        minutes; catch it and log in so later apps can mint tokens.

        A pod that has been up longer than that (a rerun, or a build that
        took its time) holds an expired code, so the login is tried with
        what the log shows from the last few minutes, and on a miss or a
        refusal the deployment is restarted once for a fresh one."""
        if self.c.cabal is None:
            raise ToolError("no cabal client configured")
        code = self.c.kubectl.logs_grep(app.namespace, app.name, BOOTSTRAP_CODE, since="4m")
        if code:
            try:
                self.c.cabal.login(code)
                self.report.note(f"{app.name}: operator logged in with the bootstrap code", self.o.say)
                return
            except ToolError as exc:
                self.o.say(f"  {app.name}: the code in the log was refused ({exc}); restarting for a fresh one")
        else:
            self.o.say(f"  {app.name}: no fresh bootstrap code in the log; restarting for one")
        self.c.kubectl.restart(app.namespace, app.name)
        since = time.monotonic()
        deadline = since + self.o.bootstrap_seconds
        while True:
            code = self.c.kubectl.logs_grep(app.namespace, app.name, BOOTSTRAP_CODE, since="4m")
            if code:
                self.o.now("")
                break
            self._waiting(f"{app.name}: waiting for a fresh bootstrap code in its log after the restart", since)
            if time.monotonic() > deadline:
                raise ToolError(f"{app.name}: no bootstrap code in its log after a restart; "
                                "is `cabal.bootstrap_code` set to `log`?")
            time.sleep(self.o.poll_seconds)
        self.c.cabal.login(code)
        self.report.note(f"{app.name}: restarted, operator logged in with the fresh code", self.o.say)

    # --- upgrade (stack#12) ---------------------------------------------------

    def upgrade(self, names: list[str], to: str = "") -> Report:
        """`to` is a release tag at `releases:` (the page's pick, `--to`); it
        wants exactly one app. Without it, each app goes to what the file
        pins, or to the newest release when it pins nothing."""
        say = self.o.say
        refuse_piece(self.stack, "upgrade", names)
        unknown = sorted(set(names) - {a.name for a in self.stack.apps})
        if unknown:
            raise ToolError(f"not in the stack file: {', '.join(unknown)}")
        if to and len(names) != 1:
            raise ToolError("a release to upgrade to is for one app: name it")
        for app in self.stack.apps:
            if names and app.name not in names:
                continue
            say(f"== {app.name}")
            self.upgrade_app(app, to)
        return self.report

    def upgrade_app(self, app: App, to: str = "") -> None:
        if not app.image:
            self.report.note(f"{app.name}: built from source (no image:), upgrade skipped", self.o.say)
            return
        tag, desired = self.resolve_release(app, to)
        assert self.c.crane is not None   # resolve_release raised if crane was not configured
        if app.from_contract:
            return self._upgrade_from_contract(app, tag, desired)
        text = self.c.github.read_file(app.deploy_repo, "gojira.yaml")
        m = IMAGE_LINE.search(text)
        if not m:
            raise ToolError(f"{app.name}: no image: line in {app.deploy_repo}'s gojira.yaml")
        current = (DIGEST.search(m.group(0)) or [None, ""])[1]
        if not current:
            # The install wrote the deploy repo's line by tag. What that tag
            # resolves to is the comparison; pinning the same bytes by digest
            # is not an upgrade (an Upgrade pressed with nothing to upgrade,
            # 2026-11-09, opened a pin PR for the image already running).
            ref = m.group(0).split(":", 1)[1].split("#", 1)[0].strip()
            try:
                current = self.c.crane.digest(ref)
            except ToolError:
                current = ""
        if current == desired:
            self.report.note(f"{app.name}: already at {desired[:19]}…, nothing to do", self.o.say)
            return
        doc = yaml.safe_load(text) or {}
        if doc.get("data_mount") and not self.o.yes:
            pvc = (doc["data_mount"] or {}).get("pvc", "?")
            raise ToolError(f"{app.name}: carries data_mount (pvc {pvc}) — back it up first, "
                            "then rerun with --yes")
        row = next((r for r in self.c.gojira.apps() if r.name == app.name), None)
        if row is None:
            raise ToolError(f"{app.name}: not connected on this Gojira; run `stack install` first")
        # One call to Gojira (gojira#178, from v1.5.0): it copies the image into
        # its registry, writes the pin into the deploy repo as itself, applies,
        # waits for the roll and records who pressed. No pin pull request, no
        # Actions run, no pin to commit by hand. The receipt below is still
        # read from the cluster: the deployment on the digest, every pod ready.
        repo = ref_parts(app.image)[0]
        ref = f"{repo}:{tag}@{desired}" if tag else f"{repo}@{desired}"
        try:
            row = self.c.gojira.upgrade(row.id, ref)
        except UpgradeUnsupported:
            self.report.note(f"{app.name}: this Gojira is older than v1.5.0; landing the pin from here",
                             self.o.say)
            self._upgrade_by_pin(app, row, text, current, desired)
        else:
            if row.status == AWAITING_PR:
                self.o.say(f"  {app.name}: {app.deploy_repo}'s rules refused Gojira's push; its pull request "
                           f"{row.setup_pr_url} deploys {tag or desired[:19]} when merged")
                self.report.waited_on.append(row.setup_pr_url)
                row = self.settle_setup_pr(app, row)
            self.report.note(f"{app.name}: Gojira copied, pinned and applied {tag or desired[:19]} "
                             f"(one commit on {app.deploy_repo}, no run)", self.o.say)
        self.wait_rolled(app, desired)
        self.report.note(f"{app.name}: upgraded {current[:19] + '…' if current else '(unpinned)'}"
                         f" -> {desired[:19]}…", self.o.say)

    def _upgrade_from_contract(self, app: App, tag: str, desired: str) -> None:
        """An app without a repository: the pin is in the contract Gojira holds,
        and one call moves it (Gojira copies, pins, applies and waits for the
        roll before it answers). There is no older way to fall back on."""
        row = next((r for r in self.c.gojira.apps() if r.name == app.name), None)
        if row is None:
            raise ToolError(f"{app.name}: not connected on this Gojira; run `stack install` first")
        held, _ = self.c.gojira.contract_of(row.id)
        m = IMAGE_LINE.search(held)
        current = (DIGEST.search(m.group(0)) or [None, ""])[1] if m else ""
        if current == desired:
            self.report.note(f"{app.name}: already at {desired[:19]}…, nothing to do", self.o.say)
            return
        doc = yaml.safe_load(held) or {}
        if doc.get("data_mount") and not self.o.yes:
            pvc = (doc["data_mount"] or {}).get("pvc", "?")
            raise ToolError(f"{app.name}: carries data_mount (pvc {pvc}) — back it up first, "
                            "then rerun with --yes")
        repo = ref_parts(app.image)[0]
        self.c.gojira.upgrade(row.id, f"{repo}:{tag}@{desired}" if tag else f"{repo}@{desired}")
        self.report.note(f"{app.name}: Gojira copied, pinned and applied {tag or desired[:19]} "
                         "(the pin is in its contract, no repository)", self.o.say)
        self.wait_ready(app)
        self.report.note(f"{app.name}: upgraded {current[:19] + '…' if current else '(unpinned)'}"
                         f" -> {desired[:19]}…", self.o.say)

    def _upgrade_by_pin(self, app: App, row: AppRow, text: str, current: str, desired: str) -> None:
        """The way before gojira#178: the pin lands from here by the file's
        gate, the pin push's contract-check failure is let finish, provision
        regenerates, the setup PR settles."""
        self.land_pin(app, text, current, desired)
        # The pin's own push CI completes first — it fails the contract check
        # by design (finding #20's guard: the workflow still carries the old
        # contract sha). Let it finish so the next run wait_rolled watches is
        # the provision's own deploy, whatever its outcome here.
        self.wait_run(app)
        self.c.gojira.provision(row.id)
        row = self.wait_provisioned(self.c.gojira.app(row.id))
        row = self.settle_setup_pr(app, row)
        if row.status == FAILED:
            raise ToolError(f"{app.name}: provision failed; see {self.app_page(row)}")
        # The mark wait_rolled takes is after settle_setup_pr: the pin's own
        # contract-check failure (expected) completed before the provision, so
        # it is the mark and the watch's `saw_running` is what tells the
        # merge's run that fails after it from that expected one.

    def land_pin(self, app: App, text: str, current: str, desired: str) -> None:
        """The one-line digest bump on the deploy repo, by the file's gate."""
        repo, tag, _ = ref_parts(app.image)
        line = f"image: {repo}@{desired}   # {tag or desired[:19]}, pinned by stack upgrade"
        new_text = IMAGE_LINE.sub(line.replace("\\", "\\\\"), text, count=1)
        title = f"upgrade {app.name} to {tag or desired[:19]}"
        if self.stack.upgrade_gate == "push":
            self.c.github.push_files(app.deploy_repo, {"gojira.yaml": new_text}, title)
            self.report.note(f"{app.name}: pin pushed to {app.deploy_repo}", self.o.say)
            return
        body = (f"Opened by `stack upgrade`: {current or '(unpinned)'} -> {desired}.\n\n"
                "The push CI on merge fails the contract check by design; the provision "
                "that follows regenerates the workflow.")
        url = self.c.github.open_pr(app.deploy_repo, {"gojira.yaml": new_text}, title, body,
                                    branch=f"upgrade/{app.name}-{desired[7:19]}")
        if self.o.merge_pins:
            self.c.github.merge_pr(url)
            self.report.note(f"{app.name}: pin merged ({url})", self.o.say)
            return
        self.o.say(f"  {app.name}: waiting for someone to merge {url}")
        self.report.waited_on.append(url)
        since = time.monotonic()
        deadline = since + self.o.pr_wait_seconds
        state = self.c.github.pr_state(url)
        while state == "open":
            self._waiting(f"{app.name}: waiting for the pin PR {url} to merge", since)
            if time.monotonic() > deadline:
                raise ToolError(f"{app.name}: {url} still open after {self.o.pr_wait_seconds:.0f}s")
            time.sleep(self.o.poll_seconds)
            state = self.c.github.pr_state(url)
        self.o.now("")
        if state != "merged":
            raise ToolError(f"{app.name}: the pin PR {url} is {state}")
        self.report.note(f"{app.name}: pin merged ({url})", self.o.say)

    def _pinned_digest(self, app: App) -> str:
        """The digest this run wrote (or kept) in the deploy repo's image:
        line, else the one the stack file pins; "" when neither names one:
        install ends at pods-ready then, as source builds always have."""
        return self._pins.get(app.name) or ref_parts(app.image)[2] or ""

    def wait_rolled(self, app: App, digest: str) -> None:
        """Done when the deployment runs the digest and its pods are ready —
        the receipt that matters, not a green run. Two exits besides the
        deadline, both a stop with the Actions URL:
        - the run's state is marked when the watch begins, and a completion that
          failed and *differs from the mark* is a failure that was not there when
          the watch began; OR
        - the watch has seen the run `queued`/`in_progress` since the mark
          (`saw_running`), so this completion belongs to a run that happened
          under the watch — even when its tuple equals the mark (the upgrade's
          mark IS the pin-push's contract-check failure, and the merge's run that
          fails after it reads the same tuple; `saw_running` is what tells the
          new failure from the old).
        `queued`/`in_progress` are waiting states, whatever they were at the mark
        — a run in flight is the thing to wait for, never a stop. Without a
        digest (a source build, or a pin by tag alone) there is nothing to wait
        for."""
        if not digest:
            return
        marked = self.c.github.last_run(app.connected_repo, WORKFLOW)
        since = time.monotonic()
        deadline = since + self.o.rollout_seconds
        saw_running = False
        while True:
            image = self.c.kubectl.deployed_image(app.namespace, app.name)
            # the pods ON the new image, not whatever is ready in the namespace:
            # the old pod stays ready while it terminates, under a template that
            # already names the new digest
            ready, total = self.c.kubectl.pods_ready(app.namespace, image)
            if digest in image and total and ready == total:
                self.o.now("")
                self.report.note(f"{app.name}: rolled, {ready}/{total} pods on {digest[:19]}…", self.o.say)
                return
            status, conclusion = self.c.github.last_run(app.connected_repo, WORKFLOW)
            self._waiting(f"{app.name}: deploy run {status}, {ready}/{total} pods on the new image: "
                          f"https://github.com/{app.connected_repo}/actions", since)
            if status in ("queued", "in_progress"):
                saw_running = True
            if status == "completed" and conclusion != "success" \
                    and ((status, conclusion) != marked or saw_running):
                raise ToolError(f"{app.name}: the deploy run failed; read "
                                f"https://github.com/{app.connected_repo}/actions")
            if time.monotonic() > deadline:
                raise ToolError(f"{app.name}: pods not on {digest[:19]}… after "
                                f"{self.o.rollout_seconds:.0f}s; see "
                                f"https://github.com/{app.connected_repo}/actions")
            time.sleep(self.o.poll_seconds)

    # --- values -------------------------------------------------------------

    def resolve(self, app: App, s: Source, label: str = "") -> str:
        if s.kind == "literal":
            return s.arg
        if s.kind == "file":
            return self._present(app, s, label).read_text().rstrip("\n")
        if s.kind == "gojira-token":
            return self.c.gojira.api_token()
        if s.kind == "template":
            return self._filled(app, label, self._present(app, s, label).read_text())
        if s.kind == "generate":
            return self._generated(app, s)
        if s.kind == "cabal-token":
            if self.c.cabal is None:
                raise ToolError(f"{app.name}: needs a cabal token but cabal is not up yet")
            if s.cabal_scope == "operator":
                # cabal 0.5.2 (#403): operator tokens come from bootstrap only. The app
                # gets the one this run logged in with; its life is cabal's
                # [cabal] operator_token_ttl_seconds (the stranger file says 90 days).
                self.o.say(f"  {app.name}: {label or s.arg} is the operator token this run logged in with "
                           "(cabal mints no long-lived operator tokens; it lasts operator_token_ttl_seconds)")
                return self.c.cabal.operator_token()
            return self.c.cabal.mint(s.cabal_sub, s.cabal_scope, self.o.token_ttl_days)
        raise ToolError(f"unknown source {s.kind}")

    def _filled(self, app: App, label: str, text: str) -> str:
        """A template with every token filled: the profile's four, Gojira's token,
        and — only when the template names them — the App's id from the env file
        and its installation id on the org, read from GitHub with the App's own
        key. The key's bytes are read by the client to sign, never kept here."""
        from stack.site import fill, tokens_in

        token = self.c.gojira.api_token()
        values = {**self.o.values, "gojira_token": token}
        wanted = tokens_in(text) & {"app_id", "installation_id"}
        if wanted:
            values.update(self._app_values(app, label, "installation_id" in wanted))
        try:
            return fill(text, values, allow=()).replace("<GOJIRA_API_TOKEN>", token)
        except ValueError as exc:
            raise ToolError(f"{app.name}: {label}: {exc}") from None

    def _app_values(self, app: App, label: str, with_installation: bool) -> dict[str, str]:
        from stack import envfile

        if self.o.env_file is None or not self.o.env_file.exists():
            raise ToolError(f"{app.name}: {label} names the GitHub App ({{app_id}}) but this run has no env file "
                            "to read GOJIRA_GITHUB_APP_ID from (the profile's env file; --env-file on the command line)")
        vals = envfile.get_all(self.o.env_file.read_text())
        app_id, pem = vals.get("GOJIRA_GITHUB_APP_ID", ""), vals.get("GOJIRA_GITHUB_APP_PEM", "")
        if not app_id:
            raise ToolError(f"{app.name}: {label} names the GitHub App but {self.o.env_file} has no "
                            "GOJIRA_GITHUB_APP_ID yet (the App card)")
        out = {"app_id": app_id}
        if with_installation:
            if not pem:
                raise ToolError(f"{app.name}: {label} needs the App's installation id, and {self.o.env_file} "
                                "has no GOJIRA_GITHUB_APP_PEM to read it with")
            org = self.o.values.get("org") or app.connected_repo.split("/")[0]
            if not hasattr(self, "_installation_id"):
                self._installation_id = self.c.github.installation_id(app_id, pem, org)
            out["installation_id"] = self._installation_id
        return out

    def _path(self, s: Source, label: str = "") -> Path:
        """A relative `file:`/`template:` path is relative to the stack file.
        `{app_pem}` in the path is the App's key wherever the App card stored it
        (GOJIRA_GITHUB_APP_PEM in the run's env file): the stranger keeps the key
        where he likes and the stack file does not name a place."""
        if "{app_pem}" in s.arg:
            p = Path(s.arg.replace("{app_pem}", self._app_pem(label))).expanduser()
            return p if p.is_absolute() else self.o.stack_dir / p
        return s.path if s.path.is_absolute() else self.o.stack_dir / s.path

    def _app_pem(self, label: str) -> str:
        from stack import envfile

        if self.o.env_file is None or not self.o.env_file.exists():
            raise ToolError(f"{label} names the App's key ({{app_pem}}) but this run has no env file to read "
                            "GOJIRA_GITHUB_APP_PEM from (the profile's env file; --env-file on the command line)")
        pem = envfile.plain(envfile.get(self.o.env_file.read_text(), "GOJIRA_GITHUB_APP_PEM"))
        if not pem:
            raise ToolError(f"{label} names the App's key but {self.o.env_file} has no GOJIRA_GITHUB_APP_PEM yet "
                            "(the App card stores it)")
        return pem

    def _present(self, app: App, s: Source, label: str) -> Path:
        """The source's file, once it is there. A missing file is a pause, not a
        stop (criterion 5): the run says which file and what it is for, tells
        on_pause, and looks again every poll (or at once when the pause's event
        is set) until it appears or file_wait_seconds pass. The file's contents
        are read by the caller, after this, and go nowhere but the cluster."""
        why = f"{app.name}: {label or s.kind + ':' + s.arg}"
        path = self._path(s, why)
        if path.exists():
            return path
        self.o.say(f"  {why} needs {path}, which is not there; put it there and the run continues")
        event = self.o.on_pause(path, why)
        deadline = time.monotonic() + self.o.file_wait_seconds
        while not path.exists():
            if time.monotonic() > deadline:
                self.o.on_resume()
                raise ToolError(f"{why}: {path} still missing after {self.o.file_wait_seconds:.0f}s")
            if event is not None:
                event.wait(self.o.poll_seconds)
                event.clear()
            else:
                time.sleep(self.o.poll_seconds)
        # A file that has just appeared may still be being written (cp creates, then
        # fills). A beat before reading it costs nothing and reads the whole file.
        time.sleep(0.2)
        self.o.on_resume()
        self.o.say(f"  {why}: {path} is there now")
        return path

    def _generated(self, app: App, s: Source) -> str:
        """Made once, kept in a 600 file next to the stack file, reused after.
        A named value (`generate:32:litellm-master-key`) is one file for the
        whole stack, so every app that names it gets the same bytes."""
        tag = s.gen_name or f"{app.name}-{s.gen_bytes}"
        keep = self.o.stack_dir / ".generated" / tag
        keep.parent.mkdir(mode=0o700, exist_ok=True)
        if keep.exists():
            return keep.read_text()
        # URL-safe base64: the same bytes, written so a Fernet key reads them.
        # cabal's master key is one (32 bytes, url-safe); standard base64 puts
        # a "+" or "/" in three keys of four, and cabal 0.7 refused to start on
        # one (the stranger run of 2026-12-13). Every other consumer takes any
        # string, so one alphabet serves all.
        value = base64.urlsafe_b64encode(_secrets.token_bytes(s.gen_bytes)).decode()
        fd = os.open(keep, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(value)
        return value
