"""The check ends with a verdict and the next press, not a count. The first
trial run's check (2026-12-16) ended "0 missing, 5 to look at" and the person
who ran it, knowing the stack, still asked whether that meant go ahead."""

from stack.preflight import Check
from stack.ui import check_section, check_verdict, grouped_checks


def test_nothing_missing_and_no_gojira_yet_says_press_install_gojira():
    checks = [Check("kubectl", "ok", "/usr/bin/kubectl"),
              Check("Gojira", "warn", "no cluster yet: Install Gojira makes x in p (r); the apps are checked once it's there")]
    level, text = check_verdict(checks, "trial1")
    assert level == "ok"
    assert text == ("Nothing is missing. Gojira isn't installed yet, so the apps can't be checked until it is. "
                    "Next: go back to trial1 and press Install Gojira.")


def test_gojira_up_and_apps_not_yet_says_press_install():
    checks = [Check("Gojira", "ok", "context c, http://gojira"),
              Check("kobo: Gojira", "warn", "not connected; Install does it")]
    assert check_verdict(checks, "trial1") == ("ok", "Nothing is missing. Next: press Install on the trial1 page.")


def test_something_missing_says_fix_it_then_check_again():
    one = [Check("crane", "fail", "crane is not on PATH"), Check("Gojira", "warn", "no cluster yet")]
    assert check_verdict(one, "t") == ("fail", "1 thing is missing (in red above). Fix it, then run the check again.")
    two = one + [Check("kubectl", "fail", "kubectl is not on PATH")]
    assert check_verdict(two, "t") == ("fail", "2 things are missing (in red above). Fix them, then run the check again.")


def test_everything_in_place_says_so_and_counts_what_to_look_at():
    done = [Check("Gojira", "ok", "context c"), Check("kobo: Gojira", "ok", "active"), Check("kobo: pods", "ok", "1/1 ready")]
    assert check_verdict(done, "t") == ("ok", "Everything is in place. Nothing to do.")
    done.append(Check("kobo: image", "warn", "runs a, the file pins b"))
    assert check_verdict(done, "t") == ("warn", "Everything is installed. 1 thing to look at (in amber above).")


def test_rows_sit_under_one_heading_each_in_reading_order():
    checks = [Check("kubectl", "ok"), Check("cabal: file:x", "ok"), Check("GitHub", "ok", "none"),
              Check("kobo: template:y", "ok"), Check("gh login", "fail", "not logged in"),
              Check("Gojira", "warn", "no cluster yet"), Check("cabal: Gojira", "warn", "not connected")]
    groups = grouped_checks(checks, ["cabal", "kobo"])
    assert [h for h, _ in groups] == ["On this machine", "GitHub", "The cluster", "cabal", "kobo"]
    assert [c.what for c in dict(groups)["GitHub"]] == ["GitHub", "gh login"]
    assert [c.what for c in dict(groups)["cabal"]] == ["cabal: file:x", "cabal: Gojira"]
    assert check_section("crane", ["kobo"]) == "On this machine"
