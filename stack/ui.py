"""`stack ui`: the same files, behind buttons (stack#12).

A local page over the profiles file. A profile's page shows what its stack
file says, a Check button (preflight), and Install / Upgrade buttons that
run the same engine the command line runs, their lines appearing as they
happen. The page never holds a secret: profiles are paths, Secrets go from
the operator's files straight to the cluster as they do on the command line.
Served on localhost only: one operator, their machine, their credentials.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from stack import envfile as _envfile
from stack import postgres as _postgres
from stack import preflight as _preflight
from stack import remove as _remove
from stack import runs as _runs
from stack import site as _site
from stack.clients import CraneCLI, GcloudCLI, GhCLI, KubectlCLI, PublicGitHub, ToolError, tool_env
from stack.model import Stack, reason
from stack.profiles import Profile, Profiles
from stack.steps import Door, newest_first, ref_parts

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def short_image(image: str) -> str:
    """`…/agent-images/kobo:v1@sha256:<64>` as `kobo:v1@sha256:<12>…`: the path is
    the install's own registry and the digest a receipt, not reading matter."""
    head, _, digest = image.partition("@")
    return head.split("/")[-1] + (f"@{digest[:19]}…" if digest else "")


def image_parts(image: str) -> tuple[str, str]:
    """(tag, digest) of an image ref; either may be empty."""
    _, tag, digest = ref_parts(image)
    return tag, digest


TEMPLATES.env.filters["short_image"] = short_image
TEMPLATES.env.filters["image_parts"] = image_parts


GOJIRA_REPO = "https://github.com/tenishai/gojira"


def shipped_stack_file(trial: bool = False) -> str:
    """The stack file that ships with the installer: what a profile reads unless
    its settings name another. Two recipes, picked by the add form's one
    question: examples/stack.yaml (your GitHub organization and a GitHub App)
    or examples/stack-trial.yaml (no GitHub at all). Empty when the checkout
    has none."""
    shipped = Path(__file__).resolve().parent.parent / "examples" / ("stack-trial.yaml" if trial else "stack.yaml")
    return str(shipped) if shipped.exists() else ""


def default_env_file(name: str) -> str:
    """Where a profile's gojira.env goes unless its settings say otherwise."""
    return f"~/.config/stack/{name}/gojira.env"


def default_kubeconfig() -> str:
    """The kubeconfig kubectl reads on this machine: $KUBECONFIG's first entry
    or ~/.kube/config. A profile on a cluster that file already knows uses it."""
    return os.environ.get("KUBECONFIG", "").split(os.pathsep)[0] or "~/.kube/config"


def new_cluster_kubeconfig(name: str) -> str:
    """A kubeconfig of the install's own for a cluster it makes, so the new
    cluster stays out of the person's other kubectl work."""
    return f"~/.kube-{name}/config"


def gojira_cache(version: str) -> Path:
    """Where a fetched Gojira release lives on this machine."""
    return Path(os.environ.get("STACK_CACHE", "~/.cache/stack")).expanduser() / "gojira" / version


def fetch_gojira(version: str, dest: Path) -> None:
    """A shallow clone of tenishai/gojira at the tag `version` into `dest`: the
    install scripts, terraform, manifests, gojira.env.example and the App doc the
    page reads. Nothing of the person's; a failed fetch leaves no half directory."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", version, GOJIRA_REPO, str(dest)],
                       capture_output=True, text=True, env=tool_env(), timeout=300)
    if r.returncode != 0:
        shutil.rmtree(dest, ignore_errors=True)
        raise ToolError(f"could not fetch Gojira {version} from {GOJIRA_REPO}: {r.stderr.strip()[-200:]}")


def newest_gojira_tag(ls_remote_text: str) -> str:
    """The newest release tag in `git ls-remote --tags` output: a version tag is
    `v1.2.3`, the newest is the highest, not the last listed, and `latest` or a
    branch is no release. None at all is a ToolError."""
    tags = newest_first([line.split("refs/tags/", 1)[1].removesuffix("^{}")
                         for line in ls_remote_text.splitlines() if "refs/tags/" in line])
    if not tags:
        raise ToolError(f"{GOJIRA_REPO} publishes no release tag yet")
    return tags[0]


def latest_gojira_release() -> str:
    """The newest release tag of tenishai/gojira, read from the repository's tags
    (`git ls-remote`, no sign-in: the repository is public). No network is a
    ToolError the press turns into a sentence."""
    r = subprocess.run(["git", "ls-remote", "--tags", "--refs", GOJIRA_REPO], capture_output=True,
                       text=True, env=tool_env(), timeout=60)
    if r.returncode != 0:
        raise ToolError(f"could not list the releases of {GOJIRA_REPO}: {r.stderr.strip()[-200:]}")
    return newest_gojira_tag(r.stdout)


def cached_gojira_releases() -> list[str]:
    """The Gojira releases already fetched onto this machine, newest first: what
    a page render may name without touching the network."""
    root = gojira_cache("x").parent
    if not root.is_dir():
        return []
    return newest_first([d.name for d in root.iterdir() if (d / "scripts" / "install.sh").exists()])


def _stack_gojira_version(stack_file: str) -> str:
    """`gojira.version` read from the stack file as written: the four tokens need
    not be filled for this one line, and a file that does not read is no version."""
    try:
        data = yaml.safe_load(Path(stack_file).expanduser().read_text())
    except Exception:
        return ""
    gojira = data.get("gojira") if isinstance(data, dict) else None
    return str((gojira or {}).get("version") or "").strip() if isinstance(gojira, dict) else ""


def _example_path(profile, checkout: Path | None = None) -> Path | None:
    """The gojira.env.example the profile's Gojira checkout ships, when one is
    under its repos dir: the gojira repo the stack references (else the first
    clone under the repos dir). The repos dir is the source; a checkout the
    operator has elsewhere is not guessed at."""
    base = Path(profile.repos).expanduser() if profile.repos else None
    guesses = []
    if checkout is not None:
        guesses.append(checkout / "gojira.env.example")
    if getattr(profile, "gojira_repo", ""):
        guesses.append(Path(profile.gojira_repo).expanduser() / "gojira.env.example")
    if base is not None:
        stack = None
        try:
            stack = Stack.load(Path(profile.stack_file).expanduser(), profile.values())
        except Exception:
            stack = None
        if stack is not None:
            for app in stack.apps:
                if "gojira" in app.repo.split("/")[-1]:
                    guesses.append(base / app.repo.split("/")[-1] / "gojira.env.example")
                    break
        guesses.append(base / "gojira" / "gojira.env.example")
    guesses.append(Path(__file__).parent.parent.parent / "gojira" / "gojira.env.example")   # a checkout beside this one
    for g in guesses:
        if g.exists():
            return g
    return None


def environment(stack: Stack | None) -> str:
    """The environment the stack's apps deploy to, when they agree on one;
    the page wears it (prod in rose) so a press is never made on the wrong one."""
    if stack is None:
        return ""
    envs = {a.environment for a in stack.apps}
    return envs.pop() if len(envs) == 1 else ""


def check_section(what: str, apps: list[str]) -> str:
    """The heading a check row sits under on the run page: the app it names,
    GitHub, the cluster, or this machine (tools, sign-in)."""
    name = what.split(":")[0]
    if name in apps:
        return name
    if name in ("gh", "gh login", "GitHub"):
        return "GitHub"
    if name in ("Gojira", "postgres"):
        return "The cluster"
    return "On this machine"


def grouped_checks(checks: list[_preflight.Check], apps: list[str]) -> list[tuple[str, list[_preflight.Check]]]:
    """The rows under their headings, each heading once, in reading order:
    this machine, GitHub, the cluster, then each app in the file's order."""
    order = ["On this machine", "GitHub", "The cluster", *apps]
    groups: dict[str, list[_preflight.Check]] = {h: [] for h in order}
    for c in checks:
        groups.setdefault(check_section(c.what, apps), []).append(c)
    return [(h, rows) for h, rows in groups.items() if rows]


def check_verdict(checks: list[_preflight.Check], profile: str) -> tuple[str, str]:
    """The check's last line: a verdict and the next thing to press. The first
    stranger run's check ended "0 missing, 5 to look at" and the person asked
    whether that meant go ahead (2026-12-16)."""
    fails = sum(1 for c in checks if c.status == "fail")
    warns = sum(1 for c in checks if c.status == "warn")
    if fails:
        return "fail", (f"{fails} thing{'s are' if fails > 1 else ' is'} missing (in red above). "
                        f"Fix {'them' if fails > 1 else 'it'}, then run the check again.")
    if any(c.what == "Gojira" and c.status == "warn" for c in checks):
        return "ok", ("Nothing is missing. Gojira isn't installed yet, so the apps can't be checked until it is. "
                      f"Next: go back to {profile} and press Install Gojira.")
    if any(c.what.endswith(": Gojira") and c.detail.startswith("not connected") for c in checks):
        return "ok", f"Nothing is missing. Next: press Install on the {profile} page."
    if warns:
        return "warn", f"Everything is installed. {warns} thing{'s' if warns > 1 else ''} to look at (in amber above)."
    return "ok", "Everything is in place. Nothing to do."


def said(run) -> str:
    """A run's status badge: what a finished check found ("nothing missing",
    "things to look at", "things missing"), else the status word."""
    if run.kind == "check" and run.finished is not None and run.lines:
        return {"ok": "nothing missing", "warn": "things to look at", "fail": "things missing"}.get(
            run.lines[-1].level, run.status)
    return run.status


TEMPLATES.env.filters["said"] = said


@dataclass
class RunWords:
    """What the run page says about a run, in one place: its title, the one
    sentence that is its outcome (with the colour it wears), and the one thing
    to do next. The page reads these; the lines are below them, folded."""
    title: str
    level: str                 # main (going) | ok | warn | fail
    outcome: str               # "" while the run goes
    next_text: str = ""        # the press after this one, as a sentence
    next_href: str = ""
    next_label: str = ""
    lines_open: bool = True    # the raw lines: open while it goes and when it stopped


def _what_words(run) -> str:
    """The apps a run is about, as words: "every app", "kobo", "kobo and litellm";
    "Gojira" for its install, "check" for a check."""
    what = (run.what or "").strip()
    if run.kind == "install.gojira":
        return "Gojira"
    if run.kind == "check":
        return "check"
    if run.kind == "remove":
        return "everything"
    if not what or what == "every app":
        return "every app" if run.kind in ("install", "upgrade") else what
    names = [w.strip() for w in what.split(",") if w.strip()]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + f" and {names[-1]}"


def run_words(run) -> RunWords:
    """The run page's words for `run` (see RunWords). A check keeps its verdict
    line as the outcome; an install says how long it took and what comes next."""
    took = _runs.duration_words(run.elapsed)
    back = (f"/p/{run.profile}", f"Back to {run.profile}")
    what = _what_words(run)
    verb = {"check": "Checking", "install.gojira": "Installing", "install": "Installing", "upgrade": "Upgrading",
            "remove": "Removing"}.get(run.kind, "Running")
    subject = run.profile if run.kind in ("check", "remove") else what
    if run.finished is None:
        going = f"{verb} {subject}"
        if run.paused is not None:
            return RunWords(going, "warn", "", lines_open=True)
        return RunWords(going, "main", "", lines_open=True)
    if run.status == "failed":
        reason = run.reason or "see the last red line below"
        return RunWords(f"{verb} {subject} stopped", "fail",
                        f"Stopped after {took}: {reason}",
                        "Fix what it names, then press again: every step reads before it writes, so the run picks "
                        "up where the cluster is.", *back, lines_open=True)
    if run.kind == "check":
        verdict = run.lines[-1] if run.lines else None
        level = {"ok": "ok", "warn": "warn", "fail": "fail"}.get(verdict.level if verdict else "", "ok")
        return RunWords("Check", level, verdict.text if verdict else "Checked.", "", *back, lines_open=False)
    if run.kind == "install.gojira":
        version = next((ln.text for ln in reversed(run.lines) if ln.text.startswith("Gojira v")), "")
        on = f"{version} is on the cluster. " if version else "Gojira is on the cluster. "
        named = ", ".join(run.apps[:-1]) + f" and {run.apps[-1]}" if len(run.apps) > 1 else "".join(run.apps)
        apps_words = f"the apps, {named}," if named else "the apps"
        return RunWords("Gojira is installed", "ok", f"Done in {took}. {on}".strip(),
                        f"Next: install {apps_words} from the {run.profile} page; the button takes you there.",
                        f"/p/{run.profile}", "Install the apps", lines_open=False)
    if run.kind == "upgrade":
        return RunWords(f"{what} upgraded", "ok", f"Done in {took}.", "", *back, lines_open=False)
    if run.kind == "remove":
        project = run.what or "the project"
        return RunWords(f"{run.profile} is removed", "ok",
                        f"Done in {took}. {project} holds nothing of this install.",
                        f"Next: on the {run.profile} page, Remove profile forgets it on this machine too.",
                        *back, lines_open=False)
    subject_up = "Every app is installed" if what == "every app" else f"{what} installed"
    next_text = "Next: open it below." if run.doors else ""
    return RunWords(subject_up, "ok", f"Done in {took}.", next_text, *back, lines_open=False)


TEMPLATES.env.globals["run_words"] = run_words
TEMPLATES.env.globals["what_words"] = _what_words
TEMPLATES.env.globals["duration_words"] = _runs.duration_words


def level_of(run) -> str:
    """A check run's rail: idle until it has run, then its summary line's level."""
    if run is None or run.finished is None or not run.lines:
        return "idle"
    return {"ok": "ok", "warn": "warn", "fail": "fail"}.get(run.lines[-1].level, "idle")


def _app_identity_in(path: Path) -> tuple[str, str]:
    """The App id + pem path an env-shaped file carries, ("", "") when unreadable."""
    try:
        vals = _envfile.get_all(path.read_text())
    except Exception:
        return ("", "")
    return (vals.get("GOJIRA_GITHUB_APP_ID", "").strip(), vals.get("GOJIRA_GITHUB_APP_PEM", "").strip())


def _app_identity_of(profile: Profile) -> tuple[str, str]:
    """The GitHub App id + pem path the install's env file carries, or ("", "")
    when the file is absent, has neither, or is unreadable. Reading the env file
    here is the same read the install and the env form do; the card only needs
    whether both are present, never their values (the pem path is shown, the
    key is not read or echoed)."""
    if not profile.env_file:
        return ("", "")
    p = Path(profile.env_file).expanduser()
    if not p.exists():
        return ("", "")
    try:
        vals = _envfile.get_all(p.read_text())
    except Exception:
        return ("", "")
    return (vals.get("GOJIRA_GITHUB_APP_ID", ""), vals.get("GOJIRA_GITHUB_APP_PEM", ""))


def _terraform_output(tf_dir: Path, name: str, env: dict[str, str]) -> str:
    """One terraform output of the install's root, read raw; "" when terraform
    cannot say (no state, no such output)."""
    try:
        r = subprocess.run(["terraform", f"-chdir={tf_dir}", "output", "-raw", name], capture_output=True,
                           text=True, timeout=120, env=tool_env(env))
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def _derived_in_env(profile: Profile) -> dict[str, str]:
    """What the install's env file holds for the knobs the values card writes,
    "" for each not set or when there is no file: the card shows the file's
    truth, not the last press."""
    empty = {k: "" for k in _site.DERIVED_KEYS}
    if not profile.env_file:
        return empty
    p = Path(profile.env_file).expanduser()
    if not p.exists():
        return empty
    try:
        text = p.read_text()
    except (OSError, ValueError):     # unreadable, or not text (UnicodeDecodeError is a ValueError)
        return empty
    # as the shell that sources the file sees each value: `"1"` and `1 ` are 1
    return {k: _envfile.plain(_envfile.get(text, k)) for k in _site.DERIVED_KEYS}


class HeldForward:
    """A port-forward kept open: `kubectl port-forward` exits on its own when the
    pod behind the Service goes away (a restart, a roll) or when the connection
    drops, and a browser tab that was working then says "NetworkError" on its
    next click (the room, trial run 3, 2026-12-19). This starts it again, as
    many times as it drops, as long as it stays up for a while between drops;
    one that dies at once three times running (the port is taken, the Service
    is not there) is given up, and `poll()` answers its exit code so the page
    can say so. `poll()` is None while the door is held, the shape
    `_port_answers` and the Open route already read."""

    GIVE_UP_AFTER = 3          # quick deaths in a row
    QUICK = 15.0               # seconds: a forward that lasted less than this died at once

    def __init__(self, start: Callable[[], Any], *, pause: float = 1.0):
        self._start = start
        self._pause = pause
        self.proc: Any = None
        self._stopped = False
        self._exit: int | None = None
        self.restarts = 0
        self._lock = threading.Lock()

    def start(self) -> None:
        self.proc = self._start()
        threading.Thread(target=self._keep, name="stack-door", daemon=True).start()

    @staticmethod
    def _exit_of(proc: Any) -> int | None:
        """Block until `proc` exits; its code. A stand-in with only `poll()` is polled."""
        if hasattr(proc, "wait"):
            return proc.wait()
        while proc.poll() is None:
            time.sleep(0.2)
        return proc.poll()

    def _keep(self) -> None:
        quick = 0
        while not self._stopped:
            born = time.monotonic()
            code = self._exit_of(self.proc)
            if self._stopped:
                return
            quick = quick + 1 if time.monotonic() - born < self.QUICK else 0
            if quick >= self.GIVE_UP_AFTER:
                with self._lock:
                    self._exit = code if code is not None else 1
                return
            time.sleep(self._pause)
            try:
                with self._lock:
                    self.proc = self._start()
                    self.restarts += 1
            except Exception:
                with self._lock:
                    self._exit = 1
                return

    def poll(self) -> int | None:
        with self._lock:
            return self._exit

    def close(self) -> None:
        self._stopped = True
        proc = self.proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass


@dataclass
class AppState:
    """What one app is doing on the cluster, in a word, for its row on the page."""
    word: str                  # not installed | starting | running | not all up | can't read the cluster
    level: str                 # idle | main | ok | warn | fail
    version: str = ""          # the tag it runs, or the start of its digest
    detail: str = ""           # "0/1 ready" and the like
    open: bool = False         # the Open button: it answers and the file gives it a door


def app_state(kc: Any, app: Any) -> AppState:
    """Read `app`'s namespace: no namespace is "not installed"; pods counted
    ready are "running" (or "starting" / "not all up"); the deployment's image
    says the version. A cluster that cannot be read says so, never a traceback."""
    try:
        if not kc.namespace_exists(app.namespace):
            return AppState("not installed", "idle")
        ready, total = kc.pods_ready(app.namespace)
        image = kc.deployed_image(app.namespace, app.name) or ""
    except ToolError as exc:
        return AppState("can't read the cluster", "fail", detail=str(exc)[:120])
    tag, digest = image_parts(image) if image else ("", "")
    version = tag or (digest[:19] + "…" if digest else "")
    if not total:
        return AppState("starting", "main", version, "no pods yet")
    if ready == total:
        return AppState("running", "ok", version, f"{ready}/{total} ready", open=bool(app.door))
    if ready == 0:
        return AppState("starting", "main", version, f"{ready}/{total} ready")
    return AppState("not all up", "warn", version, f"{ready}/{total} ready")


def _port_answers(port: int, seconds: float, proc: Any = None) -> bool:
    """True once something accepts a connection on localhost:port, polled for
    `seconds`: a port-forward takes a moment to bind. Stops early when `proc`
    (the forward) has exited: nothing is coming."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            if time.monotonic() > deadline or (proc is not None and proc.poll() is not None):
                return False
            time.sleep(0.1)


def _app_usable(app_id: str, app_pem: str) -> bool:
    """Whether the env file's App id + pem is usable enough to gate the install
    off (criterion 3, "when it shows"). All four are local checks — no network:
    both present, the pem path exists, and the pem parses as an RSA private key.
    The key is read only to test it; it is never echoed, logged, or stored
    (only the path is stored). The network checks — a JWT answering GET /app and
    the installation's coverage — are Done's job, not the card's: the card stands
    in for the install until the operator presses Done, and Done runs them."""
    if not app_id or not app_pem:
        return False
    pem = Path(app_pem).expanduser()
    if not pem.exists():
        return False
    try:
        import jwt

        jwt.encode({"iat": 0, "exp": 1, "iss": app_id}, pem.read_text(), algorithm="RS256")
    except Exception:
        return False
    return True


def _app_setup_doc(profile: Profile, checkout: Path | None = None) -> dict:
    """The GitHub App settings, read from the checkout's docs/github-app-setup.md
    at render time (criterion 3: the table has changed twice this month, so the
    card renders the doc's current table, never a copy in our tree). Returns the
    permission rows, the install steps, and whether the doc was found; a missing
    doc or checkout gets one sentence naming the profile field (the refusals' way).
    The checkout is profile.gojira_repo, else the gojira clone under the repos dir."""
    import re
    candidates = []
    if checkout is not None:
        candidates.append(checkout / "docs" / "github-app-setup.md")
    if profile.gojira_repo:
        candidates.append(Path(profile.gojira_repo).expanduser() / "docs" / "github-app-setup.md")
    if profile.repos:
        candidates.append(Path(profile.repos).expanduser() / "gojira" / "docs" / "github-app-setup.md")
    found = next((c for c in candidates if c.exists()), None)
    if found is None:
        return {"found": False, "perms": [], "steps": [], "doc": ""}
    text = found.read_text()
    # the permissions table: | Field | Level | ... rows with a permission name + a level
    perms: list[tuple[str, str]] = []
    for m in re.finditer(r"^\|\s*([A-Za-z][A-Za-z &/]+?)\s*\|\s*(Read[^|]*|Read & write|Write[^|]*)\s*\|", text, re.M):
        name = m.group(1).strip()
        if name in ("Field", "Permission"):
            continue
        perms.append((name, m.group(2).strip()))
    # the numbered install steps (section 3: Install the App)
    steps = [s.strip() for s in re.findall(r"^\s*\d+\.\s+(.+)$", text, re.M)][:6]
    return {"found": True, "perms": perms, "steps": steps, "doc": str(found)}


def make_app(profiles_path: Path, runner: _runs.Runner | None = None,
             perform: Callable = _runs.perform, preflight: Callable = _preflight.preflight,
             crane: Callable = CraneCLI, github: Callable = GhCLI, public: Callable = PublicGitHub,
             kubectl: Callable = KubectlCLI, gcloud: Callable = GcloudCLI,
             fetch: Callable[[str, Path], None] = fetch_gojira,
             latest: Callable[[], str] | None = None) -> FastAPI:
    app = FastAPI(title="stack")
    # the newest-release lookup, read at call time so a test can stand in for the
    # module's (the network is never asked in a test)
    latest = latest or (lambda: latest_gojira_release())
    runner = runner or _runs.Runner(profiles_path.parent / "runs")   # runs outlive the process (criterion 7)

    def page(name: str, request: Request, status_code: int = 200, **ctx) -> HTMLResponse:
        return TEMPLATES.TemplateResponse(request, name, {"runner": runner, **ctx}, status_code=status_code)

    def load_profile(name: str) -> Profile | None:
        return Profiles.load(profiles_path).get(name)

    def gh_of(stack: Stack | None, env: dict[str, str]):
        """gh as the operator, or the anonymous public reader for a stack file
        that says `github: false` (clients.github_for, with the fakes a test gives)."""
        return public(env=env) if stack is not None and not stack.github else github(env=env)

    def gojira_release(profile: Profile, fetching: bool = True) -> tuple[str, str]:
        """The Gojira release the page installs and why: the tag the stack file
        pins (`gojira.version`, "pinned"), else the newest release of
        tenishai/gojira ("latest"). A press looks the latest up; a render only
        names the newest release already fetched onto this machine (never the
        network), or nothing."""
        version = _stack_gojira_version(profile.stack_file)
        if version:
            return version, "pinned"
        if fetching:
            return latest(), "latest"
        cached = cached_gojira_releases()
        return (cached[0], "latest") if cached else ("", "")

    def gojira_checkout(profile: Profile, fetching: bool = True) -> Path | None:
        """The Gojira this profile installs from, in order: the profile's own
        checkout (gojira_repo, a developer's); the gojira clone under its repos
        dir; else the release the stack file names (gojira.version), or the
        newest release when it names none, fetched once into
        ~/.cache/stack/gojira/<version>. `fetching=False` only looks (a page
        render never clones and never asks the network); a press fetches, and a
        failed lookup or fetch is a ToolError the press turns into a sentence."""
        if profile.gojira_repo:
            return Path(profile.gojira_repo).expanduser()
        if profile.repos and (Path(profile.repos).expanduser() / "gojira" / "scripts" / "install.sh").exists():
            return Path(profile.repos).expanduser() / "gojira"
        version, _ = gojira_release(profile, fetching)
        if not version:
            return None
        dest = gojira_cache(version)
        if not (dest / "scripts" / "install.sh").exists():
            if not fetching:
                return None
            fetch(version, dest)
        return dest

    def notice(request: Request, status_code: int, text: str, *, title: str = "Not done",
               level: str = "fail", link: str = "", link_text: str = "") -> HTMLResponse:
        """A refusal as a page of its own, not bare text: the words a test
        checks are the words the operator reads."""
        return page("notice.html", request, status_code=status_code, title=title, text=text, level=level,
                    link=link, link_text=link_text)

    def stack_or_error(profile: Profile) -> tuple[Stack | None, str]:
        try:
            return Stack.load(profile.target().stack_file, profile.values()), ""
        except Exception as exc:  # yaml / pydantic / missing file: one sentence naming why
            return None, f"{profile.stack_file}: {reason(exc)}"

    def form_defaults() -> dict[str, Any]:
        """What the add-profile form can know without asking: the stack file
        that ships with the installer, the kubeconfig kubectl uses by default, the clusters that
        kubeconfig knows, and the accounts gcloud is logged in as (and which one it uses now). Each is a
        prefill or a pick, never a requirement; a missing tool is an empty
        list, not a page that breaks."""
        kc = default_kubeconfig()
        try:
            contexts = kubectl(env={}).list_contexts()
        except Exception:
            contexts = []
        try:
            accounts = gcloud(env={}).accounts()
            active = gcloud(env={}).account()
        except Exception:
            accounts, active = [], ""
        return {"stack_file": shipped_stack_file(), "default_kubeconfig": kc, "contexts": contexts,
                "accounts": accounts, "account": active if active in accounts else ""}

    def index_rows():
        rows = []
        for p in Profiles.load(profiles_path).profiles:
            stack, error = stack_or_error(p)
            last = next((r for r in reversed(list(runner.runs.values())) if r.profile == p.name), None)
            rows.append({"profile": p, "stack": stack, "error": error, "env": environment(stack), "last": last})
        return rows

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return page("index.html", request, rows=index_rows(), error="", defaults=form_defaults())

    @app.post("/profiles")
    def save_profile(request: Request, name: str = Form(), stack_file: str = Form(""),
                     kubeconfig: str = Form(""), cloud_account: str = Form(""), repos: str = Form(""),
                     env_file: str = Form(""), gojira_repo: str = Form(""),
                     org: str = Form(""), gcp_project: str = Form(""), region: str = Form(""), cluster: str = Form(""),
                     context: str = Form(""), github: str = Form("")):
        # A GKE context picked on the add form names three of the four things
        # (gke_<project>_<region>_<cluster>); a typed value wins over it.
        m = re.fullmatch(r"gke_([^_]+)_([^_]+)_(.+)", context.strip())
        if m:
            gcp_project, region, cluster = gcp_project or m[1], region or m[2], cluster or m[3]
        # The add form asks for no path: the stack file is the one that ships
        # with the installer, the env file lives under the profile's name, and
        # the kubeconfig is the machine's own for a cluster it already knows or
        # a file of the install's own for a cluster it makes. Profile settings
        # may name others; a typed value wins.
        name = name.strip()
        # The add form's one question picks the recipe: "no" = try it without GitHub
        stack_file = stack_file.strip() or shipped_stack_file(trial=github == "no")
        env_file = env_file.strip() or default_env_file(name)
        kubeconfig = kubeconfig.strip() or (default_kubeconfig() if context.strip() else new_cluster_kubeconfig(name))
        try:
            profile = Profile(name=name, stack_file=stack_file, kubeconfig=kubeconfig,
                              cloud_account=cloud_account.strip(), repos=repos.strip(),
                              env_file=env_file, gojira_repo=gojira_repo.strip(),
                              org=org.strip(), gcp_project=gcp_project.strip(), region=region.strip(),
                              cluster=cluster.strip())
        except ValueError as exc:
            return page("index.html", request, rows=index_rows(), error=str(exc).splitlines()[0], status_code=422,
                        defaults=form_defaults())
        book = Profiles.load(profiles_path)
        book.put(profile)
        book.save(profiles_path)
        # the Gojira release the stack file names is fetched now, once, so the
        # pages that read it (the App card, the env form) never clone at render;
        # a fetch that fails says so on the press that needs it
        try:
            gojira_checkout(profile)
        except ToolError:
            pass
        return RedirectResponse(f"/p/{profile.name}", status_code=303)

    @app.post("/profiles/{name}/delete")
    def delete_profile(name: str):
        book = Profiles.load(profiles_path)
        book.remove(name)
        book.save(profiles_path)
        return RedirectResponse("/", status_code=303)

    @app.get("/p/{name}", response_class=HTMLResponse)
    def profile_page(name: str, request: Request):
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        stack, error = stack_or_error(profile)
        runs = [r for r in runner.runs.values() if r.profile == name]
        last_check = next((r for r in reversed(runs) if r.kind == "check"), None)
        # Slice 3 (Ember 09): three Gojira states, not two —
        #   installed:    namespace + pods ready + a version  -> version + re-run button
        #   namespace-only: namespace exists but nothing answers -> say so + button
        #   empty:        no namespace                       -> "no Gojira yet" + button
        #   unknown:      kubectl itself is unreadable       -> note only, no button
        #   no-cluster:   unreadable, and the env file says terraform makes the cluster
        #                 (GOJIRA_TERRAFORM=1 with a CLUSTER)  -> the App card / Install Gojira
        # A dead kubectl must never render the empty-state nor an enabled button
        # (the page would be offering to install into a cluster it could not read).
        gojira_state = "unknown"   # installed | namespace-only | empty | unknown
        gojira_version = ""
        gojira_note = ""
        namespaces: list[str] | None = None     # the cluster's namespaces, read once: which apps are there
        ns = stack.gojira.namespace if stack is not None else "gojira"
        if stack is not None:
            try:
                kc = kubectl(env=profile.target().env)
                # list first: a kubeconfig with nothing to read (the file is not
                # there yet, a dead server) answers "no" to a namespace probe just
                # as an empty cluster does, and the stranger saw "no Gojira on this
                # cluster yet" for a cluster that did not exist
                namespaces = kc.namespaces()
                if namespaces is None:
                    raise ToolError("the cluster cannot be read")
                if kc.namespace_exists(ns):
                    ready, total = kc.pods_ready(ns)
                    if total and ready == total:
                        gojira_state = "installed"
                        gojira_version = _gojira_version(kc, ns)
                    else:
                        gojira_state = "namespace-only"
                        # a half-failed install, or a rollout where one pod still answers:
                        # "pods not all ready" is true in both; "nothing answers" is not the latter
                        gojira_note = (f"namespace {ns} exists, pods not all ready"
                                       + (f" ({ready}/{total})" if total else " (no pods)"))
                else:
                    gojira_state = "empty"
            except ToolError:
                gojira_state = "unknown"
                gojira_note = f"could not read the cluster in {profile.kubeconfig or 'the current context'}"
                # No cluster yet: the kubeconfig has nothing to read (a fresh project, or
                # a torn-down one) and the env file says terraform owns the cluster, so
                # Install Gojira makes it — the install is offered against the env file's
                # project/region/cluster, not against a cluster the page cannot see.
                env_now = _derived_in_env(profile)
                if env_now["GOJIRA_TERRAFORM"] == "1" and env_now["CLUSTER"]:
                    gojira_state = "no-cluster"
                    gojira_note = (f"{gojira_note}; the env file says terraform owns the cluster, so Install Gojira "
                                   f"makes {env_now['CLUSTER']} in {env_now['PROJECT'] or '<project>'} "
                                   f"({env_now['REGION'] or '<region>'}) and installs into it")
        # Slice 4 (criterion 3): the GitHub App is a *pause card*. It stands in for
        # the Gojira row + the Install Gojira button whenever Gojira is not yet on
        # the cluster and the env file has no usable App id + pem. Once installed
        # the card is gone (the gate is passed); an unreadable cluster (unknown)
        # offers nothing, card or button.
        app_id, app_pem = _app_identity_of(profile)
        checkout = gojira_checkout(profile, fetching=False)
        # An env file seeded from gojira.env.example carries the example's own
        # placeholder pair; that is no App, and the card must not show it as one
        example = _example_path(profile, checkout)
        if example is not None and (app_id, app_pem) == _app_identity_in(example):
            app_id, app_pem = "", ""
        # The gate passes only once the App is verified (id + pem present, the
        # path exists, the key parses) AND Gojira is installed. An installed
        # cluster shows no card (the gate is passed; see note 13: qa renders the
        # installed state, no card). A cluster Gojira is not on yet shows the card
        # whenever the App is not usable; an unreadable cluster (unknown) offers
        # nothing, card or button.
        # A stack file that says `github: false` (the trial) installs no App: no card.
        trial = _site.no_github(profile.target().stack_file)
        show_card = (not trial and gojira_state != "installed" and gojira_state != "unknown"
                     and not _app_usable(app_id, app_pem))
        # the org the card links to: the one the four things named (the App is
        # made there, where the install makes its repos); before that, the org
        # every app's repo lives in (the part before the first /) when they agree
        orgs = {a.repo.split("/")[0] for a in stack.apps} if stack is not None else set()
        stack_org = profile.org or (next(iter(orgs)) if orgs else "")
        app_setup = _app_setup_doc(profile, checkout)
        # the walkthrough as a web page at the release the page installs (the
        # one the stack file pins, else the newest release fetched here); a
        # developer's own checkout keeps the local path
        install_version, install_how = gojira_release(profile, fetching=False) if not profile.gojira_repo else ("", "")
        app_doc_url = f"{GOJIRA_REPO}/blob/{install_version}/docs/github-app-setup.md" if install_version else app_setup["doc"]
        # an installed Gojira older than the newest release fetched here: said
        # beside the running version, since Run install.sh again installs it
        ordered = newest_first([install_version, gojira_version]) if install_how == "latest" else []
        newer_release = install_version if len(ordered) == 2 and ordered[0] == install_version != gojira_version else ""
        # The four things (stack.site): shown as a card until Gojira is installed —
        # the env file Gojira installs from is written from them, so they come
        # first. The card reads back what the env file holds (never what a form
        # remembered): a missing file or knob shows as missing.
        show_values = gojira_state != "installed"
        env_has = _derived_in_env(profile)
        # The card's picks: the orgs gh belongs to and the projects gcloud sees,
        # read only while the card is shown; a tool that is not there is an
        # empty pick (a box to type into), never a page that breaks.
        gh_orgs: list[str] = []
        projects: list[dict[str, str]] = []
        if show_values:
            try:
                gh_orgs = [] if trial else github(env=profile.target().env).orgs()
            except Exception:
                gh_orgs = []
            try:
                projects = gcloud(env=profile.target().env).projects()
            except Exception:
                projects = []
        # The stack file's tokens have no values yet and the card below asks for
        # them: that is the page's first step, not an error to show in red.
        needs_four = show_values and "needs values for" in error
        # How each app with a sign-in setting treats the people who reach it,
        # on the page itself and not only in a check run's lines (stack#41:
        # the open room was written silently). Read from the template, no
        # network; nothing to say when the four are not set yet.
        sign_in: dict[str, tuple[str, _preflight.Check]] = {}
        if stack is not None:
            try:
                for c in _preflight.check_sign_in(stack, profile.target()):
                    word = {"ok": "open" if c.detail.startswith("open on purpose") else "signed in",
                            "warn": "no operator", "fail": "will not boot"}.get(c.status, c.status)
                    sign_in[c.what.split(":")[0]] = (word, c)
            except Exception:
                sign_in = {}
        # Where the person is (the page's one coloured button goes there):
        #   gojira  — Gojira is not on the cluster yet
        #   apps    — it is; not every app in the file is (its namespace is not there)
        #   done    — every app is: the stage collapses, Install folds under "Install again"
        # An app's namespace comes from the first press that touches it, so "in the
        # list" is the cheap, already-read answer to "installed"; what it is doing
        # now is read per row after the page (`/state/`).
        # True / False, or None when the cluster could not be read (then nothing is
        # claimed either way: the pickers stay, the state cell says so)
        installed: dict[str, bool | None] = {
            a.name: (None if namespaces is None else a.namespace in namespaces) for a in stack.apps
        } if stack is not None else {}
        installed_count = sum(1 for v in installed.values() if v)
        if gojira_state != "installed":
            current = "gojira"
        elif stack is not None and installed_count == len(stack.apps):
            current = "done"
        else:
            current = "apps"
        # A check older than the last install describes a cluster that is gone:
        # said so, instead of a verdict about the world before the press.
        last_install = max((r.finished or 0.0 for r in runs if r.kind != "check" and r.finished is not None), default=0.0)
        check_stale = bool(last_check is not None and last_check.finished is not None and last_install > last_check.finished)
        # Something of this install is on the cluster (Gojira, or an app's namespace),
        # or the cluster itself is there to remove, or terraform's state beside the
        # env file still holds something of it (a Remove that got part way: the
        # cluster gone, not everything): the Remove fold is offered.
        in_state = bool(profile.env_file and stack is not None and _remove.has_state_for(
            Path(profile.env_file).expanduser().parent / "terraform", stack.cluster.gcp_project, stack.cluster.name))
        removable = bool(profile.env_file) and (gojira_state in ("installed", "namespace-only", "empty") or in_state)
        return page("profile.html", request, profile=profile, stack=stack, error=error, env=environment(stack),
                    removable=removable,
                    sign_in=sign_in, installed=installed, installed_count=installed_count, current=current,
                    check_stale=check_stale,
                    runs=list(reversed(runs)), last_check=last_check, check_level=("idle" if check_stale else level_of(last_check)),
                    busy=runner.active(), gojira_state=gojira_state, gojira_version=gojira_version,
                    install_version=install_version, install_how=install_how, newer_release=newer_release,
                    gojira_note=gojira_note, show_card=show_card, app_id=app_id, app_pem=app_pem,
                    stack_org=stack_org, app_setup=app_setup, show_values=show_values,
                    values=profile.values(), values_complete=profile.values_complete(not trial), env_has=env_has,
                    trial=trial,
                    orgs=gh_orgs, projects=projects, needs_four=needs_four, app_doc_url=app_doc_url,
                    tokens=_site.TOKENS, defaults=form_defaults())

    @app.post("/p/{name}/values")
    async def save_values(name: str, request: Request):
        """The four things, one press: saved on the profile (they fill the stack
        file's tokens from now on) and written into the install's env file with
        what follows from them — the roles the apps ask for, read from their
        contracts on GitHub; the cluster each environment means; terraform on.
        A file not there yet starts from the Gojira checkout's gojira.env.example.
        Nothing touches a cluster."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        form = await request.form()
        fields = {k: str(form.get(k) or "").strip() for k in ("org", "gcp_project", "region", "cluster")}
        if _site.no_github(profile.target().stack_file):
            # the trial: no GitHub, so no organization to ask for
            fields.pop("org")
            if not all(fields.values()):
                return notice(request, 422, "all three are needed: the GCP project, the region and the cluster name",
                              level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        elif not all(fields.values()):
            return notice(request, 422, "all four are needed: the GitHub organization, the GCP project, the region "
                                        "and the cluster name", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        profile = profile.model_copy(update=fields)
        book = Profiles.load(profiles_path)
        book.put(profile)
        book.save(profiles_path)
        if not profile.env_file:
            return notice(request, 422, "saved on the profile; set the env file on the profile (Profile settings) and "
                                        "press again to write it", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        stack, error = stack_or_error(profile)
        if stack is None:
            return notice(request, 422, f"saved on the profile, but the stack file does not read with them: {error}",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        example = _example_path(profile, gojira_checkout(profile, fetching=False))
        env_path = Path(profile.env_file).expanduser()
        if not env_path.exists() and example is None:
            return notice(request, 422, f"{env_path} does not exist yet and no gojira.env.example was found to start "
                                        "it from: set the profile's Gojira checkout (Profile settings)",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        try:
            derived = _site.env_values(stack, profile.values(), gh_of(stack, profile.target().env),
                                       repo_root=profile.target().repo_root)
            _site.write_env(env_path, derived, example.read_text() if example is not None else "")
        except ToolError as exc:
            return notice(request, 422, f"saved on the profile, but the env file was not written: {exc}",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        return RedirectResponse(f"/p/{name}", status_code=303)

    @app.post("/p/{name}/check")
    def check(name: str, request: Request):
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        stack, error = stack_or_error(profile)
        if stack is None:
            return notice(request, 422, error, link=f"/p/{name}", link_text=f"Back to {name}")

        def work(run: _runs.Run):
            checks = preflight(stack, profile.target())
            for head, rows in grouped_checks(checks, [a.name for a in stack.apps]):
                run.add("head", head)
                for c in rows:
                    run.add(c.status, f"{c.what}" + (f" — {c.detail}" if c.detail else ""))
            run.add(*check_verdict(checks, name))

        return _started(request, runner.start(name, "check", "preflight", work))

    @app.post("/p/{name}/install")
    def start_install(name: str, request: Request, apps: list[str] = Form([])):
        """Install the ticked apps, or every app. Upgrades go through the
        table's release picker only: one surface, one decision per app."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        target = profile.target()

        def work(run: _runs.Run):
            # Criterion 5: a file the stack file names and nobody has put there yet is a
            # pause card on the run page (path and purpose, never contents), not a stop.
            def on_pause(path: Path, why: str) -> threading.Event:
                run.paused = _runs.Pause(str(path), why)
                return run.paused.event

            def on_resume() -> None:
                run.paused = None

            # The press is the review: PRs this run opens on the install's own repos are merged by it.
            report = perform(target, "install", apps, merge_setup_prs=True, merge_pins=True, say=run.say, now=run.set_now,
                             on_pause=on_pause, on_resume=on_resume)
            run.doors = list(report.doors)   # what to open now: a button per door on the run page
            run.add("ok", f"done: {len(report.done)} steps")

        return _started(request, runner.start(name, "install", ", ".join(apps) or "every app", work))

    # The doors this process holds open: one port-forward per (profile, app),
    # started by the Open button and kept open (restarted when it drops) while
    # `stack ui` lives. They die with it.
    forwards: dict[tuple[str, str], HeldForward] = {}

    @app.post("/p/{name}/open/{app_name}")
    def open_door(name: str, app_name: str, request: Request):
        """The Open button (install.md step 5): start the port-forward the app's
        `door:` names, wait until the local port answers, and send the browser
        there. A forward that will not open is a sentence with the command to run
        by hand, not a dead tab. Nothing is written anywhere."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        stack, error = stack_or_error(profile)
        if stack is None:
            return notice(request, 422, error, link=f"/p/{name}", link_text=f"Back to {name}")
        target_app = next((a for a in stack.apps if a.name == app_name), None)
        if target_app is None or not target_app.door:
            return notice(request, 404, f"{app_name} has no door: in the stack file", title="Nothing to open",
                          link=f"/p/{name}", link_text=f"Back to {name}")
        local, remote = target_app.door_ports
        door = Door(target_app.name, target_app.namespace, local, remote)
        held = forwards.get((name, app_name))
        if held is None or held.poll() is not None:     # not started, or given up
            env = profile.target().env
            try:
                held = HeldForward(lambda: kubectl(env=env).port_forward(door.namespace, f"svc/{door.app}", local, remote))
                held.start()
            except ToolError as exc:
                return notice(request, 502, f"could not start the port-forward: {exc}. By hand: {door.command}",
                              title=f"{door.app} did not open", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
            forwards[(name, app_name)] = held
        first = held.proc
        answered = _port_answers(local, seconds=8.0, proc=first)
        if first.poll() is not None or held.poll() is not None:
            # the forward stopped at once: the port is taken by something else, or
            # kubectl could not reach the Service. Whatever answers on the port now
            # is not the app, so this is a stop, not a redirect, and nothing is kept
            # (a forward that opened and drops later is the held one's to restart).
            held.close()
            forwards.pop((name, app_name), None)
            code = first.poll() if first.poll() is not None else held.poll()
            return notice(request, 502, f"the port-forward stopped (exit {code}): is localhost:{local} already "
                                        f"in use, or {door.app}'s Service not there? By hand: {door.command}",
                          title=f"{door.app} did not open", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        if not answered:
            return notice(request, 502, f"nothing answers on localhost:{local} yet; are {door.app}'s pods ready? "
                                        f"By hand: {door.command}",
                          title=f"{door.app} did not open", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        return RedirectResponse(door.url, status_code=303)

    @app.get("/p/{name}/env", response_class=HTMLResponse)
    def env_page(name: str, request: Request):
        """The install's gojira.env, as a form. Values come from the file, docs
        from the profile's gojira.env.example, and the picks (PROJECT, CLUSTER)
        list what this machine can see — gcloud's projects and the kubeconfig's
        contexts — so the operator can tell a name from the project it holds."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        env_path = Path(profile.env_file).expanduser() if profile.env_file else None
        env_error = ""
        raw = ""
        if env_path is None:
            env_error = "this profile has no env file yet — set one in Profile settings (Gojira env file)"
        elif not env_path.exists():
            env_error = f"no such file: {env_path}"
        else:
            raw = env_path.read_text()

        # docs: the example's one-liner where it has one, else the page's own
        example = _example_path(profile, gojira_checkout(profile, fetching=False))
        example_docs = _envfile.example_docs(example.read_text()) if example and example.exists() else {}
        docs = {k: (example_docs.get(k) or fallback) for k, fallback in _envfile.KNOWN_KNOBS}
        values = _envfile.get_all(raw) if raw else {k: "" for k, _ in _envfile.KNOWN_KNOBS}

        contexts: list[str] = []
        ctx_note = ""
        if not profile.kubeconfig:
            ctx_note = "no kubeconfig pinned on the profile"
        else:
            try:
                contexts = kubectl(env=profile.target().env).list_contexts()
            except ToolError:
                ctx_note = f"could not read the contexts in {profile.kubeconfig}"
        projects: list[dict] = []
        account = ""
        try:
            gc = gcloud(env=profile.target().env)
            projects = gc.projects()
            account = gc.account()
        except ToolError:  # a dead gcloud is a note, not a page error
            projects, account = [], ""
        return page("env.html", request, profile=profile, env_path=env_path, env_error=env_error,
                    values=values, docs=docs, contexts=contexts, ctx_note=ctx_note, projects=projects,
                    account=account)

    @app.post("/p/{name}/env")
    async def env_save(name: str, request: Request):
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        if not profile.env_file:
            return notice(request, 422, "this profile has no env file to save to; set one in Profile settings first",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        form = await request.form()
        # every knob the form shows is passed through, empty included: a key the
        # file carries and the operator cleared becomes `KEY=` (env.sh reads it as
        # unset); a key not in the file and empty is simply not appended.
        values = {k: str(form.get(k) or "").strip() for k in _envfile.KNOWN_KEYS}
        try:
            _envfile.save_env_file(Path(profile.env_file).expanduser(), values)
        except ToolError as exc:
            return notice(request, 422, str(exc), level="warn", link=f"/p/{name}/env", link_text="Back to the form")
        return RedirectResponse(f"/p/{name}/env", status_code=303)

    @app.get("/p/{name}/state/{app_name}", response_class=HTMLResponse)
    def state(name: str, app_name: str, request: Request):
        """One app's state from the cluster, loaded into its row after the page:
        what it is doing now, the version it runs, and Open once it answers."""
        profile = load_profile(name)
        stack, error = stack_or_error(profile) if profile else (None, "no such profile")
        app_ = next((a for a in stack.apps if a.name == app_name), None) if stack else None
        if app_ is None or profile is None:
            return HTMLResponse(error or f"no app {app_name!r}", status_code=404)
        return page("_state.html", request, profile=profile, app=app_,
                    state=app_state(kubectl(env=profile.target().env), app_))

    @app.get("/p/{name}/tags/{app_name}", response_class=HTMLResponse)
    def tags(name: str, app_name: str, request: Request):
        """The releases at the app's `releases:`, as a pick-one form; loaded
        into the app table after the page, since crane takes a moment. The one
        the deploy repo pins now is left out (read by digest, not from the
        stack file: the file carries no version)."""
        profile = load_profile(name)
        stack, error = stack_or_error(profile) if profile else (None, "no such profile")
        app_ = next((a for a in stack.apps if a.name == app_name), None) if stack else None
        if app_ is None:
            return HTMLResponse(error or f"no app {app_name!r}", status_code=404)
        if profile is None:
            return HTMLResponse("no such profile", status_code=404)
        env = profile.target().env
        try:
            tags = _runs.available_tags(app_, crane(env))
        except ToolError as exc:
            return page("_tags.html", request, profile=profile, app=app_, tags=[], current="", pvc="", error=str(exc))
        current = _runs.current_release(app_, gh_of(stack, env), crane(env), tags)
        return page("_tags.html", request, profile=profile, app=app_, tags=tags, current=current,
                    pvc=_runs.data_pvc(app_, gh_of(stack, env)), busy=runner.active(), error="")

    @app.post("/p/{name}/upgrade-to")
    def upgrade_to(name: str, request: Request, app_name: str = Form(alias="app"), tag: str = Form(""),
                   yes: bool = Form(False)):
        """Run the upgrade of that app to the picked release: one call to Gojira,
        which copies, pins the deploy repo and rolls. The stack file is not
        written: it carries no version, and the pin lives in the deploy repo."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        if runner.active():
            return _started(request, None)
        target = profile.target()
        stack, error = stack_or_error(profile)
        app_ = next((a for a in stack.apps if a.name == app_name), None) if stack else None
        back = dict(link=f"/p/{name}", link_text=f"Back to {name}")
        if app_ is None:
            return notice(request, 422, error or f"no app {app_name!r}", **back)
        # Every refusal comes before anything runs. A pick that is what already
        # runs is the run's own "already at …, nothing to do".
        if not tag:
            return notice(request, 422, f"{app_name}: pick a release first", level="warn", **back)
        pvc = _runs.data_pvc(app_, gh_of(stack, target.env))
        if pvc and not yes:
            return notice(request, 422, f"{app_name}: {pvc} holds its data; tick the backup box first",
                          level="warn", **back)

        def work(run: _runs.Run):
            run.add("info", f"{app_name}: asking Gojira for {tag} (the stack file carries no version; "
                            + (f"the pin lands in {app_.deploy_repo})" if app_.deploy_repo
                               else "the pin lands in the contract Gojira holds)"))
            report = perform(target, "upgrade", [app_name], merge_setup_prs=True, merge_pins=True, yes=yes,
                             to=tag, say=run.say, now=run.set_now)
            run.add("ok", f"done: {len(report.done)} steps")

        return _started(request, runner.start(name, "upgrade", f"{app_name} to {tag}", work))

    def _started(request: Request, run: _runs.Run | None):
        if run is None:
            # a run can finish in the gap between start() returning None and active();
            # then there is no active run and nothing to point at
            active = runner.active()
            if active is None:
                return notice(request, 409, "a run just finished; press again", level="info", link="/", link_text="Profiles")
            return notice(request, 409, f"a run is already going: #{active.id} {active.kind} on {active.profile}",
                          title="One run at a time", level="warn", link=f"/runs/{active.id}", link_text="Watch it")
        return RedirectResponse(f"/runs/{run.id}", status_code=303)

    @app.post("/p/{name}/install-gojira")
    def install_gojira(name: str, request: Request):
        """Slice 3 (criteria 2, 4): the Gojira underneath the stack. One press runs
        the profile's Gojira checkout's `scripts/install.sh` as a subprocess under
        the pinned env — `GOJIRA_ENV` points at the profile's env file, so install.sh
        reads the values it sourced there; nothing is sourced into this process and
        no env value ever appears on a run line. Done means the Gojira pod is ready
        and `/healthz` answers with a version. Refused, with a sentence naming which,
        when the profile has no env file or no Gojira checkout."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        env_path = Path(profile.env_file).expanduser() if profile.env_file else None
        # Refused before anything runs: name the thing that is missing, and only it.
        if env_path is None:
            return notice(request, 422, "Install Gojira needs the profile's env file (Gojira env file) set first",
                          level="warn", link=f"/p/{name}/env", link_text="Go to the env form")
        if not env_path.exists():
            return notice(request, 422, f"no such env file: {env_path}", level="warn",
                          link=f"/p/{name}/env", link_text="Go to the env form")
        # the checkout: the profile's own, the repos dir's clone, or the release the
        # stack file names (else the newest), fetched now if it is not on this
        # machine yet. The page named a release before the press (the pin, or the
        # newest fetched so far); the press looks the newest up again, and a
        # release published in between is said on the run, not silently installed.
        named, how = gojira_release(profile, fetching=False) if not profile.gojira_repo else ("", "")
        try:
            repo = gojira_checkout(profile)
        except ToolError as exc:
            why = (f"the stack file pins gojira.version: {named}" if how == "pinned"
                   else "the stack file names no gojira.version, so the newest release is what it installs; "
                        "name one to pin it")
            return notice(request, 422, f"Install Gojira could not fetch Gojira: {exc}. {why}",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        installing = repo.name if repo is not None and repo.parent == gojira_cache("x").parent else ""
        newer_than_named = installing if named and installing and installing != named else ""
        if repo is None or not (repo / "scripts" / "install.sh").exists():
            return notice(request, 422, f"Install Gojira needs a Gojira checkout: {repo or 'none'} has no "
                                        "scripts/install.sh (gojira_repo in Profile settings names a developer's "
                                        "checkout; leave it empty to install a release)",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        stack, _ = stack_or_error(profile)
        target = profile.target()
        ns = stack.gojira.namespace if stack else "gojira"
        target_env = target.env
        target_env["GOJIRA_ENV"] = str(env_path)
        # terraform's state lives beside the env file, not in the fetched release
        env_now = _derived_in_env(profile)
        tf_dir, tf_note = _remove.terraform_dir(env_path.parent, repo, gojira_cache("x").parent,
                                                env_now["PROJECT"], env_now["CLUSTER"])
        target_env["TF_DIR"] = str(tf_dir)
        target_env.setdefault("TF_PLUGIN_CACHE_DIR", str(gojira_cache("x").parent.parent / "terraform-plugins"))
        Path(target_env["TF_PLUGIN_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
        # the Postgres piece (provider gcp): its terraform file sits beside Gojira's
        # in TF_DIR and makes the server when these say so; the admin password
        # travels as an ephemeral variable, in the environment, never on a line
        pg_env = _postgres.terraform_env(stack, target.stack_file.parent) if stack else {}
        pg_words = (_postgres.words_for(stack.postgres, pg_env["TF_VAR_postgres_instance"])
                    if stack and stack.postgres and pg_env else "")
        target_env.update(pg_env)

        def work(run: _runs.Run):
            run.add("head", "install.gojira")
            if tf_note:
                run.add("info", tf_note)
            if pg_words:
                run.add("info", f"with the stack's Postgres: {pg_words}")
            # a pem path written as ~/… (an older card stored it as typed) is one
            # install.sh cannot find: expand it in the file first, and say so
            pem = _envfile.plain(_envfile.get(env_path.read_text(), "GOJIRA_GITHUB_APP_PEM"))
            if pem.startswith("~"):
                _envfile.save_env_file(env_path, {"GOJIRA_GITHUB_APP_PEM": str(Path(pem).expanduser())})
                run.add("info", f"GOJIRA_GITHUB_APP_PEM was {pem}; written as its full path, which install.sh can read")
            if newer_than_named:
                run.add("info", f"{newer_than_named} was published after the page named {named}; installing it")
            run.add("info", f"running {repo / 'scripts' / 'install.sh'} under the env file {env_path}")
            rc = _run_install(repo, target_env, run)
            if rc != 0:
                # a non-zero exit is a stop: raise so the run is marked failed the way
                # every other run is (the script's own last line is already a red stop)
                raise ToolError(f"scripts/install.sh exited {rc}")
            if pg_env:
                # the server's address, from terraform's output into the install's
                # record: the stack run reads it there and never runs terraform
                host = _terraform_output(tf_dir, "postgres_host", target_env)
                if not host:
                    raise ToolError("terraform made no Postgres: its output postgres_host is empty (was the cluster made "
                                    "by terraform, GOJIRA_TERRAFORM=1? the stack's terraform runs with it)")
                _envfile.save_env_file(env_path, {_postgres.HOST_KEY: host})
                run.add("ok", f"the stack's Postgres {pg_env['TF_VAR_postgres_instance']} answers at {host} "
                              f"(written into the env file as {_postgres.HOST_KEY}); Install makes the apps' databases on it")
            # done means the Gojira pod is ready and /healthz answers with a version
            kc = kubectl(env=target_env)
            try:
                ready, total = kc.pods_ready(ns)
            except ToolError:
                ready, total = 0, 0
            if not total or ready != total:
                run.add("fail", f"stopped: {ready}/{total} Gojira pods ready")
                run.ok = False
                return
            run.add("ok", f"{ready}/{total} Gojira pods ready")
            # the version: /healthz (the port-forwarded Gojira) primarily, the
            # gojira-install ConfigMap as fallback. open_gojira gives the client;
            # a ToolError there (namespace gone between the check and now) is not
            # a failed install — the pods are ready; fall back to the ConfigMap.
            gojira = None
            if stack is not None:
                try:
                    _, gojira = _runs.open_gojira(stack, target, say=run.say)
                except ToolError:
                    gojira = None
            try:
                version = _gojira_version(kc, ns, gojira)
            finally:
                if gojira is not None:
                    gojira.close()
            if version and version != "running, version unknown":
                run.add("ok", f"Gojira {version}")
            else:
                run.add("warn", "Gojira is up; could not read its version")

        # the apps' names ride with the run, so Done can say what comes next by name
        return _started(request, runner.start(name, "install.gojira", "Gojira (scripts/install.sh)", work,
                                              apps=[a.name for a in stack.apps] if stack else []))

    @app.post("/p/{name}/app-card")
    async def app_card_done(name: str, request: Request):
        """Slice 4 (criterion 3): the pause card's Done button. The operator has
        typed the App id and the pem path; Done runs the three checks and says
        which failed: (a)+(b) the pem parses and a JWT signed with it answers GET
        /app for that id (one call, app_identity), and (c) the App's installation
        reaches every repo the stack file names (or is installed on all).
        Nothing is stored but the id and the path, in the install's env file
        (save_env_file, byte-for-byte lossless for the rest). A failure names the
        check and stays on the card; a pass writes the two keys and redirects
        back to the profile, where the card is now gone."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        if not profile.env_file:
            return notice(request, 422, "the card stores the id and pem path in the install's env file; "
                                        "this profile has no env file — set one in Profile settings first",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        form = await request.form()
        app_id = str(form.get("app_id") or "").strip()
        pem = str(form.get("app_pem") or "").strip()
        if not app_id or not pem:
            return notice(request, 422, "both the App id and the pem path are needed before Done can check",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        gh = github(env=profile.target().env)
        # (a)+(b) then (c), in order: the first failure names itself and stays on
        # the card. Both methods get the id and the pem's PATH and read the key
        # themselves, used only to sign; its bytes never appear here or on a page.
        try:
            gh.app_identity(app_id, pem)
        except ToolError as exc:
            return notice(request, 422, f"the App check failed: {exc}", level="warn",
                          link=f"/p/{name}", link_text=f"Back to {name}")
        # (c) the installation covers the repos the stack file names
        stack, error = stack_or_error(profile)
        repos: list[str] = []
        if stack is not None:
            repos = sorted({a.repo for a in stack.apps} | {a.deploy_repo for a in stack.apps if a.deploy_repo})
        try:
            gh.installation_covers(app_id, pem, repos)
        except ToolError as exc:
            return notice(request, 422, f"the App check failed: {exc}", level="warn",
                          link=f"/p/{name}", link_text=f"Back to {name}")
        # pass: store only the id and the path, lossless for the rest of the file.
        # The path is stored expanded: Gojira's scripts test it as a shell string,
        # where `~` is a character (the stranger typed ~/x.pem; Done passed, since
        # Python expands it; install.sh stopped with "pem not found at ~/x.pem").
        try:
            _envfile.save_env_file(Path(profile.env_file).expanduser(),
                                   {"GOJIRA_GITHUB_APP_ID": app_id, "GOJIRA_GITHUB_APP_PEM": str(Path(pem).expanduser())})
        except ToolError as exc:
            return notice(request, 422, f"checked, but could not write the env file: {exc}", level="warn",
                          link=f"/p/{name}", link_text=f"Back to {name}")
        return RedirectResponse(f"/p/{name}", status_code=303)

    def _gojira_version(kubectl, ns: str, gojira=None) -> str:
        """The running version, read where Gojira actually puts it. `GET /healthz`
        answers {"ok": true, "version": ...} (gojira web/__init__.py); the ConfigMap
        Gojira writes is `gojira-install`/`GOJIRA_VERSION` (bootstrap.sh), not
        `gojira-version`/`version` — that one is never written, so it was the wrong
        source. Installs older than v1.0.0 have neither: "running, version unknown",
        never a blank."""
        try:
            if gojira is not None:
                v = (gojira.health() or {}).get("version")
                if v:
                    return v
        except ToolError:
            pass
        try:
            v = kubectl.configmap_value(ns, "gojira-install", "GOJIRA_VERSION")
            if v:
                return v
        except ToolError:
            pass
        return "running, version unknown"

    @app.post("/p/{name}/remove")
    def remove_install(name: str, request: Request, confirm: str = Form("")):
        """Remove everything this install made in its project, as a run: what only
        the stack knows (the room's agent files in the registry, its buckets),
        then Gojira's own uninstall with --purge from the fetched release whose
        terraform state names the cluster, then that script's --check as the
        verdict. Confirmed by typing the cluster's name. Nothing on this machine
        is removed: that is Remove profile, after."""
        profile = load_profile(name)
        if profile is None:
            return notice(request, 404, f"no profile {name!r}", title="No such profile", link="/", link_text="Profiles")
        stack, error = stack_or_error(profile)
        if stack is None:
            return notice(request, 422, error, link=f"/p/{name}", link_text=f"Back to {name}")
        cluster = stack.cluster.name
        project = stack.cluster.gcp_project
        if confirm.strip() != cluster:
            return notice(request, 422, f"Type the cluster name, {cluster}, to confirm; nothing was removed.",
                          title="Not removed", level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        env_path = Path(profile.env_file).expanduser() if profile.env_file else None
        if env_path is None or not env_path.exists():
            return notice(request, 422, "Remove needs the profile's env file (the one Gojira was installed with); "
                                        "nothing was removed.", level="warn", link=f"/p/{name}/env", link_text="Go to the env form")
        repo = gojira_checkout(profile, fetching=False)
        if repo is None or not (repo / "scripts" / "uninstall.sh").exists():
            return notice(request, 422, "Remove needs a Gojira checkout with scripts/uninstall.sh; none is fetched on "
                                        "this machine (press Install Gojira once to fetch a release); nothing was removed.",
                          level="warn", link=f"/p/{name}", link_text=f"Back to {name}")
        target = profile.target()
        target_env = dict(target.env)
        target_env["GOJIRA_ENV"] = str(env_path)
        # the state `terraform destroy` needs lives beside the env file (moved there
        # from the fetched release on the first run after that change)
        tf_dir, tf_note = _remove.terraform_dir(env_path.parent, repo, gojira_cache("x").parent, project, cluster)
        target_env["TF_DIR"] = str(tf_dir)
        target_env.setdefault("TF_PLUGIN_CACHE_DIR", str(gojira_cache("x").parent.parent / "terraform-plugins"))
        Path(target_env["TF_PLUGIN_CACHE_DIR"]).mkdir(parents=True, exist_ok=True)
        made_here = _remove.has_state_for(tf_dir, project, cluster)
        left = _remove.leftovers(stack, profile.values(), target.stack_file.parent)
        gc = gcloud(env=target.env)
        checkout = repo

        def work(run: _runs.Run):
            if tf_note:
                run.add("info", tf_note)
            run.add("head", "what only the stack knows")
            if left.bundle_registry:
                images = _remove.packages_under(gc.artifact_images(left.bundle_registry), left.bundle_registry)
                for image in images:
                    gc.delete_artifact_image(image)
                    run.add("info", f"deleted the agent files {image}")
                if not images:
                    run.add("info", f"no agent files under {left.bundle_registry}")
            for bucket in left.buckets:
                run.add("info", f"deleted the bucket {bucket}" if gc.delete_bucket(bucket) else f"no bucket {bucket}")
            if stack.postgres is not None:
                dbs = [db.name for _, db in _postgres.wanted(stack)]
                if stack.postgres.provider == "gcp":
                    run.add("info", "the database server goes in the terraform step below, with "
                                    f"everything {', '.join(dbs) or 'the apps'} kept in it")
                else:
                    run.add("warn", "your own database server is not touched; drop what this install made on it by hand: "
                                    + " ".join(f'DROP DATABASE "{d}"; DROP USER "{d}";' for d in dbs))
            if not made_here:
                run.add("warn", f"no terraform state on this machine names {cluster} in {project} (made elsewhere, or by "
                                f"hand); Gojira's uninstall runs from {checkout} and the cluster may be left for you to delete")
            run.add("head", f"Gojira's uninstall, from {checkout}")
            before = len(run.lines)
            rc = _run_script(checkout, "uninstall.sh", ["--purge", "--yes"], target_env, run)
            failed_steps = sum(1 for ln in run.lines[before:] if ln.text.startswith("FAILED:"))
            # terraform's own refusal, when the script stopped on one (its box
            # drawing stripped): the reason the run leads with
            errors = [ln.text.lstrip("│ ").strip() for ln in run.lines[before:]
                      if ln.text.lstrip("│ ").startswith("Error:")]
            # The sweep is the verdict, whatever the script's exit code: an empty
            # project is a removed install even when a step on the way reported a
            # failure a later step finished (the registry refusing an image's
            # manifests for a few seconds, deleted by the purge; trial, 2026-12-20).
            # Three kinds of thing count as left: what the sweep lists as left or
            # found; what it lists as kept (a purge keeps nothing, so after one a
            # kept line is a leftover: the apps repo when the script stopped before
            # its purge step); and what terraform's state still holds, which the
            # sweep never heard of (the database server's endpoint, 2026-12-30).
            run.add("head", f"what is left in {project}")
            since = len(run.lines)
            _run_script(checkout, "uninstall.sh", ["--check"], target_env, run)
            still = [t.split(None, 1)[1] for t in (ln.text for ln in run.lines[since:])
                     if t.startswith(("left ", "found ", "kept "))]
            in_state = _remove.state_resources(tf_dir)
            if in_state:
                run.add("info", f"terraform's state still holds {len(in_state)}: {', '.join(in_state)}")
                still.append(f"{len(in_state)} thing{'s' if len(in_state) > 1 else ''} terraform could not destroy "
                             f"({', '.join(in_state)})")
            if still:
                why = f" The uninstall stopped at: {errors[0]}" if errors else ""
                raise ToolError(f"{len(still)} thing{'s' if len(still) > 1 else ''} of the install still in {project}: "
                                + "; ".join(still) + f". Press Remove again in a few minutes.{why}")
            if failed_steps:
                run.add("warn", f"Gojira's uninstall reported {failed_steps} failure{'s' if failed_steps != 1 else ''} "
                                f"on the way (its FAILED lines above) that a later step finished; the sweep finds nothing left")
            elif rc != 0:
                run.add("warn", "Gojira's uninstall ended with an error on the way (above) that a later step finished; "
                                "the sweep finds nothing left")

        return _started(request, runner.start(name, "remove", project, work))

    def _run_install(repo: Path, env: dict[str, str], run: _runs.Run) -> int:
        return _run_script(repo, "install.sh", [], env, run)


    def _run_script(repo: Path, name: str, args: list[str], env: dict[str, str], run: _runs.Run) -> int:
        """Run the checkout's scripts/<name> as a subprocess, streaming its
        stdout line by line onto the run. The values travel in the environment
        (the scripts source gojira.env from GOJIRA_ENV), never on the command
        line, so no value appears on a run line. Returns the exit code; a non-zero
        exit is a stop the script's own last line carries."""
        import subprocess
        script = str(repo / "scripts" / name)
        proc = subprocess.Popen(["bash", script, *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1, env=tool_env(env))
        assert proc.stdout is not None
        for line in proc.stdout:
            run.say(line)          # strips the terminal's colour codes; "== " lines are headings
        return proc.wait()

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_page(run_id: int, request: Request):
        run = runner.runs.get(run_id)
        if run is None:
            return notice(request, 404, f"no run #{run_id}",
                          title="No such run", link="/", link_text="Profiles")
        profile = load_profile(run.profile)
        stack = stack_or_error(profile)[0] if profile else None
        return page("run.html", request, run=run, env=environment(stack))

    @app.post("/runs/{run_id}/resume")
    def run_resume(run_id: int, request: Request):
        """The pause card's Done: the person says the file is there; the engine
        looks at once instead of at its next poll. Nothing else changes: a file
        still missing keeps the card up."""
        run = runner.runs.get(run_id)
        if run is None:
            return notice(request, 404, f"no run #{run_id}", title="No such run", link="/", link_text="Profiles")
        if run.paused is not None:
            run.paused.event.set()
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.get("/runs/{run_id}/lines", response_class=HTMLResponse)
    def run_lines(run_id: int, request: Request):
        run = runner.runs.get(run_id)
        if run is None:
            return HTMLResponse("", status_code=404)
        profile = load_profile(run.profile)
        stack = stack_or_error(profile)[0] if profile else None
        # the polled response also refreshes the header's badge and title
        return page("_lines.html", request, run=run, env=environment(stack), oob=True)

    return app


def serve(profiles_path: Path, port: int) -> None:
    import uvicorn

    print(f"stack ui on http://127.0.0.1:{port}  (profiles: {profiles_path})")
    uvicorn.run(make_app(profiles_path), host="127.0.0.1", port=port, log_level="warning")


__all__ = ["make_app", "serve", "ToolError"]
