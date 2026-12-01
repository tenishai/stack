"""The page before a cluster exists (STATUS Next after #31): a kubeconfig with
nothing to read was "unknown" — no App card, no Install Gojira — though
terraform would make the cluster. When the env file says GOJIRA_TERRAFORM=1 and
names a CLUSTER, the page says "no cluster yet", names what the install makes,
and offers the card or the button. Every test here fails at 0ff7f32."""

from stack.profiles import Profiles
from tests.test_install_gojira import _fake_install, _k8s, _site, _wait


def _say_terraform(site, *, project="vidios-qa", region="us-central1", cluster="gojira-sandbox", terraform="1"):
    lines = [ln for ln in site.env.read_text().splitlines()
             if not ln.startswith(("PROJECT=", "CLUSTER=", "REGION=", "GOJIRA_TERRAFORM="))]
    lines += [f"PROJECT={project}", f"REGION={region}", f"CLUSTER={cluster}", f"GOJIRA_TERRAFORM={terraform}"]
    site.env.write_text("\n".join(lines) + "\n")


def test_an_unreadable_cluster_with_terraform_in_the_env_file_is_no_cluster_yet(tmp_path):
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
    _say_terraform(site)
    page = site.get("/p/prod").text
    assert "no cluster yet" in page
    assert "makes gojira-sandbox in vidios-qa (us-central1)" in page          # what the press will do
    assert 'action="/p/prod/install-gojira"' in page and "Install Gojira" in page
    assert "The install is not offered" not in page


def test_a_kubeconfig_that_reads_nothing_is_no_cluster_yet_not_an_empty_cluster(tmp_path):
    """The stranger's profile pins ~/.kube-<name>/config, not there until terraform
    writes it; kubectl then talks to nothing and says "no" to a namespace probe
    exactly as an empty cluster does. The page said "no Gojira on this cluster
    yet" and offered to install onto a cluster that did not exist."""
    from tests.fakes import FakeKubectl

    class Nothing(FakeKubectl):
        def namespaces(self):
            return None                    # the real client: unreadable = None

        def namespace_exists(self, ns):
            return False                   # the real client: a non-zero exit, same as "not found"

    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=Nothing())
    _say_terraform(site)
    page = site.get("/p/prod").text
    assert "no cluster yet" in page and "no Gojira on this cluster yet" not in page
    assert "makes the cluster first" in page


def test_install_gojira_is_offered_without_a_checkout_on_the_profile(tmp_path):
    """The release is fetched at gojira.version since 7fef2fb, so a stranger's
    profile has no gojira_repo; the page still gated the button on it and said
    "Set the profile's Gojira checkout" (found on the stranger run)."""
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
    _say_terraform(site)
    book = Profiles.load(site.profiles_path)
    book.put(book.get("prod").model_copy(update={"gojira_repo": ""}))
    book.save(site.profiles_path)
    page = site.get("/p/prod").text
    assert 'action="/p/prod/install-gojira"' in page and "Install Gojira" in page
    assert "Gojira checkout" not in page.split("Profile settings")[0]


def test_without_terraform_in_the_env_file_it_stays_unknown(tmp_path):
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
    _say_terraform(site, terraform="")
    page = site.get("/p/prod").text
    assert "Could not read this cluster" in page and "no cluster yet" not in page
    assert "/p/prod/install-gojira" not in page
    _say_terraform(site, cluster="")                                          # terraform on, but no cluster named
    page = site.get("/p/prod").text
    assert "no cluster yet" not in page and "/p/prod/install-gojira" not in page


def test_no_cluster_yet_shows_the_app_card_first_when_the_app_is_not_set_up(tmp_path):
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True), noapp=True)
    _say_terraform(site)
    page = site.get("/p/prod").text
    assert 'action="/p/prod/app-card"' in page                                # the App gate still comes first
    assert "/p/prod/install-gojira" not in page


def test_install_gojira_runs_from_no_cluster_yet(tmp_path):
    """The route never needed the cluster: install.sh runs terraform first."""
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
    _say_terraform(site)
    r = site.post("/p/prod/install-gojira", follow_redirects=False)
    assert r.status_code == 303
    _wait(site.runner.runs[1])
    assert any("GOJIRA_ENV=" in ln.text for ln in site.runner.runs[1].lines)


# --- what the black-box run found on 9da09d8 ---------------------------------------


def test_the_knob_is_read_as_the_shell_reads_it(tmp_path):
    """`GOJIRA_TERRAFORM="1"` and `GOJIRA_TERRAFORM=1 ` are 1 to bash; `= 1` is not."""
    for value, is_on in (('"1"', True), ("1 ", True), ("'1'", True), (" 1", False), ("true", False)):
        site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
        _say_terraform(site, terraform=value)
        page = site.get("/p/prod").text
        assert ("no cluster yet" in page) is is_on, value


def test_an_env_file_that_is_not_text_leaves_the_page_standing(tmp_path):
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True))
    site.env.write_bytes(b"\xff\xfe not text")
    r = site.get("/p/prod")
    assert r.status_code == 200 and "Could not read this cluster" in r.text


def test_the_card_state_still_says_no_cluster_yet(tmp_path):
    site = _site(tmp_path, install=_fake_install(tmp_path), kubectl=_k8s(dead=True), noapp=True)
    _say_terraform(site)
    page = site.get("/p/prod").text
    assert "no cluster yet" in page and "makes gojira-sandbox in vidios-qa (us-central1)" in page
    assert 'action="/p/prod/app-card"' in page and "/p/prod/install-gojira" not in page
