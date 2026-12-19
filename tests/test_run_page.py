"""The run page leads with the outcome. A person opening it wants three things:
what this run is, how it ended (or how long it has been going and on what),
and what to press next. The tools' lines are there, under a fold: open while
the run goes and when it stopped, closed when it is done. Colour codes a tool
wrote for a terminal never reach the page. Shaz read run #6 (2026-12-19): 171
lines of terraform in "[1m"/"[0m" dress and no way back."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from stack.clients import ToolError
from stack.runs import Run, Runner, duration_words, plain
from stack.steps import Door, Report
from stack.ui import HeldForward, make_app, run_words
from tests.fakes import FakeGcloud, FakeGitHub

DOGFOOD = __import__("pathlib").Path(__file__).parent.parent / "examples" / "dogfood" / "stack.yaml"
KUBE = "~/.kube-dogfood-test/config"


def _wait(run, seconds=10):
    deadline = time.monotonic() + seconds
    while run.finished is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert run.finished is not None


def test_terminal_colour_codes_are_stripped_where_a_line_is_recorded():
    assert plain("\x1b[1m== terraform: cluster gojira-sandbox\x1b[0m") == "== terraform: cluster gojira-sandbox"
    assert plain('\x1b[0m\x1b[1mgoogle_project_service.enabled["iam.googleapis.com"]: Creating...\x1b[0m\x1b[0m') \
        == 'google_project_service.enabled["iam.googleapis.com"]: Creating...'
    run = Run(1, "p", "install.gojira", "Gojira")
    run.say("\x1b[1m== terraform: the cluster\x1b[0m\n")       # a script's heading, dressed
    run.add("info", "\x1b[32m    gemini-3.8-flash\x1b[0m")
    run.set_now("\x1b[1mwaiting\x1b[0m")
    assert [(ln.level, ln.text) for ln in run.lines] == [("head", "terraform: the cluster"), ("info", "    gemini-3.8-flash")]
    assert run.now == "waiting"


def test_how_long_a_run_took_in_a_persons_words():
    assert [duration_words(s) for s in (0, 40, 60, 185, 192, 3600, 4380)] == \
        ["0 s", "40 s", "1 min", "3 min", "3 min 12 s", "1 h", "1 h 13 min"]


def _finished(kind, what, *, ok, lines=(), doors=(), took=125.0):
    run = Run(7, "stack-62", kind, what, started=1000.0)
    for level, text in lines:
        run.add(level, text)
    run.doors = list(doors)
    run.finished, run.ok = 1000.0 + took, ok
    return run


def test_the_words_for_each_kind_of_run_and_how_it_ended():
    gojira = _finished("install.gojira", "Gojira (scripts/install.sh)", ok=True,
                       lines=[("info", "running install.sh"), ("ok", "1/1 Gojira pods ready"), ("ok", "Gojira v1.10.4")])
    gojira.apps = ["litellm", "cabal", "liminal", "kobo"]
    w = run_words(gojira)
    assert (w.title, w.level, w.outcome) == ("Gojira is installed", "ok", "Done in 2 min. Gojira v1.10.4 is on the cluster.")
    # the cold reader (Qwen, 2026-12-19) did not know what "the apps" were or where "back on stack-62" was
    assert w.next_text == "Next: install the apps, litellm, cabal, liminal and kobo, from the stack-62 page; the button takes you there."
    assert w.next_href == "/p/stack-62" and w.next_label == "Install the apps" and w.lines_open is False
    gojira.apps = []                                       # a run kept from before the names were recorded
    assert run_words(gojira).next_text == "Next: install the apps from the stack-62 page; the button takes you there."

    apps = _finished("install", "every app", ok=True, doors=[Door("kobo", "kobo", 8090, 80)], took=61 * 60)
    w = run_words(apps)
    assert (w.title, w.outcome, w.next_text) == ("Every app is installed", "Done in 1 h 1 min.", "Next: open it below.")
    assert w.next_label == "Back to stack-62" and w.lines_open is False
    one = _finished("install", "kobo, litellm", ok=True)
    assert run_words(one).title == "kobo and litellm installed" and run_words(one).next_text == ""

    stopped = _finished("install", "every app", ok=False, took=40,
                        lines=[("head", "kobo"), ("fail", "stopped: kobo: the agent onigiri did not come up: Deploy wiring: refused")])
    w = run_words(stopped)
    assert (w.title, w.level) == ("Installing every app stopped", "fail")
    assert w.outcome == "Stopped after 40 s: kobo: the agent onigiri did not come up: Deploy wiring: refused"
    assert "press again" in w.next_text and w.next_label == "Back to stack-62" and w.lines_open is True

    check = _finished("check", "preflight", ok=True, lines=[("ok", "gh — logged in"),
                                                          ("ok", "Nothing is missing. Next: press Install on the stack-62 page.")])
    w = run_words(check)
    assert (w.title, w.level, w.outcome) == ("Check", "ok", "Nothing is missing. Next: press Install on the stack-62 page.")
    assert w.lines_open is False

    going = Run(8, "stack-62", "install", "every app")
    w = run_words(going)
    assert (w.title, w.level, w.outcome, w.lines_open) == ("Installing every app", "main", "", True)
    assert run_words(Run(9, "stack-62", "check", "preflight")).title == "Checking stack-62"
    assert run_words(Run(10, "stack-62", "install.gojira", "Gojira (scripts/install.sh)")).title == "Installing Gojira"


def _site(tmp_path, perform):
    runner = Runner()
    site = TestClient(make_app(tmp_path / "p.yaml", runner, perform=perform, preflight=lambda s, t: [],
                               github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: FakeGcloud()))
    site.post("/profiles", data={"name": "dogfood", "stack_file": str(DOGFOOD), "kubeconfig": KUBE})
    return site, runner


def test_the_page_leads_with_the_outcome_and_folds_the_lines(tmp_path):
    def perform(target, action, apps, *, say=print, **_):
        say("== kobo")
        say("\x1b[1m  kobo: connected (app 4)\x1b[0m")
        if "boom" in apps:
            raise ToolError("kobo: the agent onigiri did not come up: Deploy wiring: refused")
        return Report(done=["kobo: connected"], doors=[Door("kobo", "kobo", 8090, 80)])

    site, runner = _site(tmp_path, perform)
    site.post("/p/dogfood/install", data={"apps": ["kobo"]}, follow_redirects=False)
    _wait(runner.runs[1])
    page = site.get("/runs/1").text
    assert "<h1 id=\"run-title\">kobo installed" in page
    assert "Done in 0 s." in page and "Next: open it below." in page and "Back to dogfood" in page
    assert "[1m" not in page and "[0m" not in page and "kobo: connected (app 4)" in page
    assert '<details class="lines">' in page            # done: the lines are folded closed
    assert page.index('class="verdict ok"') < page.index('<details class="lines">') < page.index('id="doors"')
    assert "hx-trigger" not in page

    site.post("/p/dogfood/install", data={"apps": ["boom"]}, follow_redirects=False)
    _wait(runner.runs[2])
    page = site.get("/runs/2").text
    assert "<h1 id=\"run-title\">Installing boom stopped" in page and 'class="verdict fail"' in page
    assert "Stopped after 0 s: kobo: the agent onigiri did not come up: Deploy wiring: refused" in page
    assert '<details class="lines" open>' in page       # stopped: the reason is in the lines, so they are open
    assert "press again" in page and "Back to dogfood" in page


def test_a_going_run_says_how_long_and_on_what_and_the_lines_stay_open(tmp_path):
    gate = threading.Event()

    def perform(target, action, apps, *, say=print, now=lambda t: None, **_):
        say("== litellm")
        now("litellm: waiting for its pod (for 40 s)")
        gate.wait(5)
        return Report(done=["litellm: connected"])

    site, runner = _site(tmp_path, perform)
    site.post("/p/dogfood/install", data={"apps": ["litellm"]}, follow_redirects=False)
    deadline = time.monotonic() + 5
    while runner.runs[1].now == "" and time.monotonic() < deadline:
        time.sleep(0.02)
    page = site.get("/runs/1").text
    assert "<h1 id=\"run-title\">Installing litellm" in page and 'class="going"' in page
    assert "litellm: waiting for its pod (for 40 s)" in page and "hx-trigger" in page
    assert '<details class="lines" open>' in page and 'class="verdict' not in page   # no outcome yet
    partial = site.get("/runs/1/lines").text
    assert 'id="run-title" hx-swap-oob="true"' in partial      # the title settles with the run
    gate.set()
    _wait(runner.runs[1])
    assert "litellm installed" in site.get("/runs/1").text


class _Proc:
    """A port-forward that lives for `life` seconds, then exits."""

    def __init__(self, life: float, code: int = 1):
        self._end = time.monotonic() + life
        self._code = code
        self.terminated = False

    def poll(self):
        return self._code if time.monotonic() >= self._end else None

    def wait(self):
        while self.poll() is None:
            time.sleep(0.01)
        return self._code

    def terminate(self):
        self.terminated = True
        self._end = 0


def test_a_held_forward_is_started_again_when_it_drops_and_given_up_when_it_cannot_live():
    lives = iter([0.05, 10.0])                        # dropped once, then stays
    starts = []

    def start():
        p = _Proc(next(lives))
        starts.append(p)
        return p

    held = HeldForward(start, pause=0.01)
    held.start()
    deadline = time.monotonic() + 3
    while len(starts) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(starts) == 2 and held.poll() is None and held.restarts == 1
    held.close()
    assert starts[1].terminated

    dying = HeldForward(lambda: _Proc(0.01, code=7), pause=0.01)   # the port is taken: dies at once, every time
    dying.start()
    deadline = time.monotonic() + 3
    while dying.poll() is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert dying.poll() == 7 and dying.restarts == HeldForward.GIVE_UP_AFTER - 1


@pytest.mark.parametrize("what,words", [("every app", "every app"), ("kobo", "kobo"), ("a, b, c", "a, b and c")])
def test_the_apps_a_run_is_about_read_as_words(what, words):
    assert run_words(Run(1, "p", "install", what)).title == f"Installing {words}"
