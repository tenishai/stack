"""The engine behind both the command line and the buttons.

`perform` is what `stack install` and `stack upgrade` do once the arguments
are parsed: open the hands on the install (kubectl on the pinned context,
Gojira through its port-forward, gh, crane, cabal over HTTP), run the steps, report
through `say`. The CLI prints each line; the UI keeps them in a `Run` and
shows them while they happen.

A `Target` is what a command line and a profile both reduce to: the stack
file, where the repo clones are, and the environment every tool
call is pinned to (KUBECONFIG, CLOUDSDK_CORE_ACCOUNT). Runs happen one at a
time — one operator, one machine — and live in memory: `stack ui` restarted
forgets them, the cluster and the repos remember.
"""

from __future__ import annotations

import json
import re
import threading
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from stack.clients import (
    CraneCLI,
    CraneClient,
    HelmCLI,
    HttpCabal,
    HttpGojira,
    KubectlCLI,
    ToolError,
    github_for,
)
from stack.model import TOOL_GATEWAY, App, Stack, reason
from stack.steps import (
    DIGEST,
    IMAGE_LINE,
    Clients,
    Installer,
    Options,
    Report,
    refuse_piece,
    version_tags,
)

LEVELS = ("head", "info", "ok", "warn", "fail")
# Terminal colour and cursor codes. A tool that writes for a terminal (terraform,
# gcloud) dresses its lines in them; a page shows them as "[1m" and "[0m" around
# every word (Shaz's screenshot of run #6, 2026-12-19). Stripped where a line is
# recorded, so no page, file or test ever sees one.
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]|\x1b[=>]")


def plain(text: str) -> str:
    """`text` with its terminal codes removed."""
    return ANSI.sub("", text)


def duration_words(seconds: float) -> str:
    """How long a run took, the way a person says it: "40 s", "3 min", "1 h 12 min"."""
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m} min" if s < 10 else f"{m} min {s} s"
    h, m = divmod(m, 60)
    return f"{h} h {m} min" if m else f"{h} h"


@dataclass
class Target:
    stack_file: Path
    repos: Path | None = None       # default: the stack file's directory
    cabal_port: int = 17497
    env: dict[str, str] = field(default_factory=dict)
    values: dict[str, str] = field(default_factory=dict)   # org/project/region/cluster: fill the stack file's tokens
    env_file: Path | None = None                            # the install's gojira.env (the App's id + pem for a template)

    @property
    def repo_root(self) -> Path:
        return self.repos or self.stack_file.parent


def open_gojira(stack: Stack, target: Target, say: Callable[[str], None] = print) -> tuple[KubectlCLI, HttpGojira]:
    """kubectl on the install's context and Gojira behind it, or a ToolError
    that says which context was looked at — before anything is touched."""
    kubectl = KubectlCLI(stack.gojira.kube_context, env=target.env)
    context = kubectl.current_context()
    if not kubectl.namespace_exists(stack.gojira.namespace):
        # A stranger's current context can be any cluster at all, and a
        # missing KUBECONFIG is the usual cause.
        raise ToolError(f"kubectl context {context!r} has no namespace {stack.gojira.namespace!r}.\n"
                        "Is KUBECONFIG the install's (the file `make install` wrote)? "
                        "Pin the context with gojira.kube_context in the stack file.")
    say(f"Gojira: context {context}, namespace {stack.gojira.namespace}")
    return kubectl, HttpGojira(kubectl, stack.gojira.url, stack.gojira.namespace)


def perform(target: Target, action: str, apps: list[str], *, merge_setup_prs: bool = False,
            yes: bool = False, merge_pins: bool = False, to: str = "", write: bool = False,
            say: Callable[[str], None] = print,
            on_pause: Callable[[Path, str], threading.Event | None] | None = None,
            on_resume: Callable[[], None] | None = None,
            now: Callable[[str], None] | None = None) -> Report:
    """`stack install`, `stack upgrade` or `stack config` on `target`. Raises ToolError with
    the sentence to show; never prints a traceback. `on_pause(path, why)` is
    told when the run waits for a file a person must put there (criterion 5)
    and may answer an Event that cuts the wait short; `on_resume()` when the
    file is there. The CLI passes neither and the run polls."""
    def _no_pause(path: Path, why: str) -> threading.Event | None:
        return None

    pause_cb: Callable[[Path, str], threading.Event | None] = on_pause or _no_pause
    resume_cb: Callable[[], None] = on_resume or (lambda: None)
    now_cb: Callable[[str], None] = now or (lambda text: None)
    try:
        stack = Stack.load(target.stack_file, target.values)
    except ValueError as exc:
        raise ToolError(f"{target.stack_file}: {reason(exc)}") from None
    # `tool-gateway` named where it cannot be: a sentence before anything is opened
    refuse_piece(stack, action, apps)
    try:
        kubectl, gojira = open_gojira(stack, target, say)
    except ToolError as exc:
        raise ToolError(f"cannot reach Gojira: {exc}") from None
    env = target.env
    cabal = None
    try:
        if action == "upgrade":
            clients = Clients(gojira=gojira, kubectl=kubectl, github=github_for(stack, env), crane=CraneCLI(env))
            opts = Options(stack_dir=target.stack_file.parent, repo_root=target.stack_file.parent,
                           merge_setup_prs=merge_setup_prs, yes=yes, merge_pins=merge_pins, say=say, now=now_cb, on_pause=pause_cb, on_resume=resume_cb,
                           values=target.values, env_file=target.env_file)
            return Installer(stack, clients, opts).upgrade(apps, to)
        if action == "config":
            clients = Clients(gojira=gojira, kubectl=kubectl, github=github_for(stack, env))
            opts = Options(stack_dir=target.stack_file.parent, repo_root=target.repo_root, say=say, now=now_cb,
                           on_pause=pause_cb, on_resume=resume_cb, values=target.values, env_file=target.env_file)
            return Installer(stack, clients, opts).config(apps, write)
        if action != "install":
            raise ToolError(f"no such action {action!r}")
        cabal_app = next((x for x in stack.apps if x.bootstrap == "cabal"), None)
        if cabal_app is not None and apps and cabal_app.name not in apps \
                and not any(x.needs_cabal() for x in stack.apps if x.name in apps):
            cabal_app = None  # the named apps neither are cabal nor mint on it
        if cabal_app is not None:
            ns, svc, port = cabal_app.namespace, f"svc/{cabal_app.name}", target.cabal_port
            cabal = HttpCabal(f"http://127.0.0.1:{port}", forward=lambda: kubectl.port_forward(ns, svc, port, 80))
        # helm only when this run installs the tool gateway: a file without the
        # block, or a run of named apps, never needs it on the machine
        helm = (HelmCLI(stack.gojira.kube_context, env=env)
                if stack.tool_gateway is not None and (not apps or TOOL_GATEWAY in apps) else None)
        clients = Clients(gojira=gojira, kubectl=kubectl, github=github_for(stack, env), cabal=cabal,
                          crane=CraneCLI(env), helm=helm)
        opts = Options(stack_dir=target.stack_file.parent, repo_root=target.repo_root,
                       merge_setup_prs=merge_setup_prs, say=say, now=now_cb, on_pause=pause_cb, on_resume=resume_cb,
                       values=target.values, env_file=target.env_file)
        return Installer(stack, clients, opts).install(apps)
    finally:
        gojira.close()
        if cabal is not None:
            cabal.close()


# --- releases: what the stack file could pin next ------------------------------


def available_tags(app: App, crane: CraneClient, limit: int = 20) -> list[str]:
    """The version-looking tags published at `releases:`, newest first."""
    if not app.releases:
        raise ToolError(f"{app.name}: no releases: in the stack file to list releases from")
    return version_tags(crane, app.releases, limit)


def data_pvc(app: App, github) -> str:
    """The PVC the app's deploy repo mounts (`data_mount.pvc`), or "" — what
    the backup gate is about, so the page can name it instead of asking
    "if it has one"."""
    if not app.deploy_repo:
        return ""
    try:
        doc = __import__("yaml").safe_load(github.read_file(app.deploy_repo, "gojira.yaml")) or {}
    except (ToolError, Exception):
        return ""
    return str((doc.get("data_mount") or {}).get("pvc") or "")


def current_release(app: App, github, crane: CraneClient, tags: list[str]) -> str:
    """Which of `tags` the deploy repo pins now, by digest: the one the picker
    leaves out. "" when the pin is none of them (a build of the install's own,
    a tag not listed), or when the deploy repo cannot be read. The digests are
    read in parallel: one registry round trip per tag, not twenty in a row."""
    if not app.deploy_repo or not tags:
        return ""
    try:
        m = IMAGE_LINE.search(github.read_file(app.deploy_repo, "gojira.yaml"))
    except ToolError:
        return ""
    pinned = (DIGEST.search(m.group(0)) if m else None)
    if not pinned:
        return ""

    def digest(tag: str) -> str:
        try:
            return crane.digest(f"{app.releases}:{tag}")
        except ToolError:
            return ""

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=8) as pool:
        digests = list(pool.map(digest, tags))
    return next((t for t, d in zip(tags, digests, strict=True) if d == pinned.group(1)), "")


# --- runs, kept for the page ---------------------------------------------------


@dataclass
class Line:
    level: str
    text: str


@dataclass
class Pause:
    """Slice 5 (criterion 5): the run is waiting for a person to put a file where
    the stack file names it. The page shows the path and what the file is for,
    never its contents; Done sets the event and the engine looks again at once."""
    path: str
    why: str
    event: threading.Event = field(default_factory=threading.Event)


@dataclass
class Run:
    id: int
    profile: str
    kind: str          # check, install, upgrade
    what: str          # the apps named, for the page
    started: float = field(default_factory=time.time)
    finished: float | None = None
    ok: bool | None = None
    lines: list[Line] = field(default_factory=list)
    paused: Pause | None = None
    # What the run is waiting on right now (Options.now): shown under the lines
    # while it runs, never kept; a restarted `stack ui` has nothing to show here.
    now: str = ""
    # What a finished install offers to open (Report.doors); the page shows a button per door.
    doors: list = field(default_factory=list)
    # The apps the stack file names, so a finished Gojira install can say what comes next by name.
    apps: list[str] = field(default_factory=list)
    # Slice 6 (criterion 7): every line also goes to the run's file, so a restarted
    # `stack ui` shows what completed. Set by the Runner; None for an unkept run.
    sink: Callable[[dict], None] | None = field(default=None, repr=False, compare=False)

    @property
    def status(self) -> str:
        if self.finished is None:
            return "paused" if self.paused is not None else "running"
        return "done" if self.ok else "failed"

    def add(self, level: str, text: str) -> None:
        assert level in LEVELS
        text = plain(text)
        self.lines.append(Line(level, text))
        if self.sink is not None:
            self.sink({"level": level, "text": text})

    def set_now(self, text: str) -> None:
        self.now = plain(text)

    def say(self, text: str) -> None:
        """The engine's `say` (and a script's stdout): `== app` headings,
        everything else a step."""
        text = plain(text).rstrip()
        if text.startswith("== "):
            self.add("head", text[3:])
        elif text.strip():
            self.add("info", text.strip())

    @property
    def elapsed(self) -> float:
        """Seconds the run took, or has taken so far."""
        return (self.finished or time.time()) - self.started

    @property
    def reason(self) -> str:
        """Why a failed run stopped: its last red line, without the "stopped: " it
        was recorded with. "" for a run that did not fail."""
        if self.status != "failed":
            return ""
        last = next((ln.text for ln in reversed(self.lines) if ln.level == "fail"), "")
        for prefix in ("stopped: ", "crashed: "):
            if last.startswith(prefix):
                return last[len(prefix):]
        return last


RESTART_LINE = ("stack ui stopped while this run was going. Nothing is lost that a second press "
                "cannot continue: every step reads before it writes, so press again and the run "
                "picks up where the cluster is.")


class Runner:
    """One run at a time, in a thread. With a `store` directory every run is
    also a file there, `<id>.jsonl` (one header, then a line per line, then the
    end), so a restarted `stack ui` shows every run that ever ran under these
    profiles (criterion 7). A run the file never saw end is shown as failed with
    one line saying the UI stopped under it; the engine is idempotent, so the
    person presses again."""

    def __init__(self, store: Path | None = None):
        self.runs: dict[int, Run] = {}
        self._busy = threading.Lock()
        self.store = store
        if store is not None:
            store.mkdir(parents=True, exist_ok=True)
            try:
                store.chmod(0o700)
            except OSError:
                pass
            for f in sorted(store.glob("*.jsonl"), key=lambda q: int(q.stem) if q.stem.isdigit() else 0):
                run = self._load(f)
                if run is not None:
                    self.runs[run.id] = run

    @staticmethod
    def _load(f: Path) -> Run | None:
        records = []
        for raw in f.read_text().splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                records.append(json.loads(raw))
            except ValueError:
                continue   # a half-written last line: the process died mid-write
        if not records or records[0].get("kind") is None:
            return None
        head = records[0]
        run = Run(id=int(head["id"]), profile=head["profile"], kind=head["kind"], what=head.get("what", ""),
                  started=float(head.get("started", 0)), apps=list(head.get("apps") or []))
        ended = None
        for rec in records[1:]:
            if "level" in rec:
                run.lines.append(Line(rec["level"], rec["text"]))
            elif "finished" in rec:
                ended = rec
        if ended is None:
            run.lines.append(Line("fail", RESTART_LINE))
            run.finished, run.ok = f.stat().st_mtime, False
        else:
            run.finished, run.ok = float(ended["finished"]), bool(ended.get("ok"))
        return run

    def _keep(self, run: Run) -> None:
        """Open the run's file with its header; every later record is appended."""
        if self.store is None:
            return
        path = self.store / f"{run.id}.jsonl"
        head = {"id": run.id, "profile": run.profile, "kind": run.kind, "what": run.what, "started": run.started,
                "apps": run.apps}
        path.write_text(json.dumps(head) + "\n")
        path.chmod(0o600)

        def sink(rec: dict) -> None:
            with path.open("a") as fh:
                fh.write(json.dumps(rec) + "\n")
        run.sink = sink

    def active(self) -> Run | None:
        return next((r for r in self.runs.values() if r.finished is None), None)

    def start(self, profile: str, kind: str, what: str, work: Callable[[Run], None],
              apps: list[str] | None = None) -> Run | None:
        """The new run, or None when one is already going. `apps` are the stack
        file's app names, kept with the run so its page can name them."""
        if not self._busy.acquire(blocking=False):
            return None
        run = Run(id=(max(self.runs) + 1 if self.runs else 1), profile=profile, kind=kind, what=what,
                  apps=list(apps or []))
        self.runs[run.id] = run
        self._keep(run)

        def go():
            try:
                work(run)
                run.ok = True
            except ToolError as exc:
                run.add("fail", f"stopped: {exc}")
                run.ok = False
            except Exception as exc:  # a bug, not a tool's no: still shown, never a hung page
                run.add("fail", f"crashed: {exc!r}")
                run.add("info", traceback.format_exc().strip().splitlines()[-1])
                run.ok = False
            finally:
                run.finished = time.time()
                if run.sink is not None:
                    run.sink({"finished": run.finished, "ok": run.ok})
                self._busy.release()

        threading.Thread(target=go, name=f"stack-run-{run.id}", daemon=True).start()
        return run
