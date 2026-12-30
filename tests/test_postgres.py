"""The Postgres piece (stack#42): one `postgres:` block, a database and a user
per app that asks, each address in a Secret of its own; off when absent. Every
test here fails at c3b84d2 (no postgres: block, no database-url source, no
{database_url} token, no databases step)."""

import re
from pathlib import Path

import pytest
import yaml

from stack import postgres as pg
from stack import remove
from stack.clients import ToolError
from stack.model import Source, Stack
from stack.preflight import check_postgres
from stack.runs import Target
from stack.steps import Clients, Installer, Options
from tests.fakes import FakeCrane, FakeGitHub, FakeGojira, FakeKubectl

CLUSTER = {"name": "c", "gcp_project": "p", "location": "us-central1"}
KOBO = {"name": "kobo", "repo": "o/kobo", "image": "ghcr.io/o/kobo", "releases": "ghcr.io/o/kobo",
        "databases": [{"name": "kobo"}],
        "secrets": {"kobo-config": {"config.yaml": "template:kobo.yaml"}}}
BAB = {"name": "bab", "repo": "o/bab", "image": "ghcr.io/o/bab", "releases": "ghcr.io/o/bab",
       "databases": [{"name": "bab", "scheme": "postgresql+psycopg"}, {"name": "openfga", "scheme": "postgres"}],
       "secrets": {"bab-secrets": {"BAB_DATABASE_URL": "database-url:bab"},
                   "openfga-secrets": {"OPENFGA_DATASTORE_URI": "database-url:openfga"}}}


def _stack(apps, postgres=None, **top):
    doc = {"cluster": CLUSTER, "github": False, "apps": apps, **top}
    if postgres is not None:
        doc["postgres"] = postgres
    return Stack.model_validate(doc)


def _kubectl(log=""):
    k = FakeKubectl(ready={"kobo": (1, 1), "bab": (1, 1)})
    k.job_log = log
    return k


def _installer(tmp_path, stack, kubectl, env_file=None):
    (tmp_path / "kobo.yaml").write_text('db_url: "{database_url}"\nworkdir: /data/work\n')
    crane = FakeCrane()
    for app in stack.apps:
        # the upstream's clone under --repos: a contract and a k8s/base, and one release
        up = tmp_path / "repos" / app.name
        (up / "k8s" / "base").mkdir(parents=True, exist_ok=True)
        (up / "gojira.yaml").write_text(f"app: {app.name}\nclass: web\nport: 8080\n")
        (up / "k8s" / "base" / "deployment.yaml").write_text("kind: Deployment\n")
        crane.tags_by[app.releases] = ["v1.0.0"]
        crane.digests[f"{app.releases}:v1.0.0"] = "sha256:" + "ab" * 32
    lines: list[str] = []
    waits: list[str] = []
    o = Options(stack_dir=tmp_path, repo_root=tmp_path / "repos", poll_seconds=0, rollout_seconds=0.5,
                database_wait_seconds=0.5, say=lines.append, now=waits.append,
                values={"project": "p", "region": "us-central1", "cluster": "c", "operator": "me@x"},
                env_file=env_file)
    clients = Clients(gojira=FakeGojira(), kubectl=kubectl, github=FakeGitHub(), crane=crane)
    return Installer(stack, clients, o), lines, waits


def _env(tmp_path, host="10.1.2.3"):
    f = tmp_path / "gojira.env"
    f.write_text("PROJECT=p\nREGION=us-central1\nCLUSTER=c\nGOJIRA_TERRAFORM=1\n" + (f"POSTGRES_HOST={host}\n" if host else ""))
    return f


# --- the file -----------------------------------------------------------------

def test_the_block_is_optional_and_databases_need_it():
    s = _stack([{**KOBO, "databases": []}])
    assert s.postgres is None
    with pytest.raises(ValueError, match=r"kobo: databases: need the postgres: block"):
        _stack([KOBO])
    s = _stack([KOBO, BAB], postgres={})
    assert s.postgres is not None and s.postgres.provider == "gcp" and s.postgres.tier == "db-g1-small"
    assert [d.name for _, d in pg.wanted(s)] == ["kobo", "bab", "openfga"]
    assert s.apps[1].database("openfga").scheme == "postgres"


def test_a_database_url_names_one_of_the_apps_databases_and_names_are_one_apps():
    assert Source.parse("database-url:bab").kind == "database-url"
    with pytest.raises(ValueError, match="database-url takes the name"):
        Source.parse("database-url:Not A Name")
    with pytest.raises(ValueError, match=r"bab: database-url:ledger names no database of this app"):
        _stack([{**BAB, "databases": [{"name": "bab"}], "secrets": {"s": {"U": "database-url:ledger"}}}], postgres={})
    with pytest.raises(ValueError, match="two apps ask for a database of the same name"):
        _stack([KOBO, {**BAB, "databases": [{"name": "kobo"}], "secrets": {}}], postgres={})
    with pytest.raises(ValueError, match="provider"):
        _stack([KOBO], postgres={"provider": "aws"})


def test_the_example_carries_the_block_commented_and_the_template_takes_the_token():
    root = Path(__file__).parent.parent
    text = (root / "examples" / "stack.yaml").read_text()
    assert "# postgres:" in text and "# databases: [{name: kobo}]" in text
    tmpl = (root / "examples" / "stack" / "kobo-config.template.yaml").read_text()
    assert 'db_url: "{database_url}"' in tmpl
    # the trial carries the same block and its template the same token
    trial = (root / "examples" / "stack-trial.yaml").read_text()
    assert "# postgres:" in trial and "# databases: [{name: kobo}]" in trial
    assert 'db_url: "{database_url}"' in (root / "examples" / "stack" / "kobo-config.trial.template.yaml").read_text()
    four = {"org": "o", "project": "p", "region": "r", "cluster": "c"}
    s = Stack.load(root / "examples" / "stack.yaml", four)
    assert s.postgres is None and not s.apps[-1].databases
    # with the two lines uncommented the same file asks for the room's database
    live = text.replace("# postgres:\n#   provider: gcp", "postgres:\n  provider: gcp").replace(
        "    # databases: [{name: kobo}]", "    databases: [{name: kobo}]")
    p = root / "examples" / "stack.live.yaml"
    try:
        p.write_text(live)
        s2 = Stack.load(p, four)
    finally:
        p.unlink()
    assert s2.postgres is not None and s2.apps[-1].databases[0].name == "kobo"


# --- what the step makes -----------------------------------------------------

def test_sql_carries_verifiers_not_passwords_and_makes_owner_and_schema():
    dbs = [d for d in _stack([BAB], postgres={}).apps[0].databases]
    sql = pg.sql_for(dbs, {"bab": "pw-bab", "openfga": "pw-fga"})
    assert "pw-bab" not in sql and "pw-fga" not in sql
    assert sql.count("SCRAM-SHA-256$4096:") == 2
    for n in ("bab", "openfga"):
        assert f"CREATE USER \"{n}\"" in sql and f"CREATE DATABASE \"{n}\" OWNER \"{n}\"" in sql
        assert f"GRANT \"{n}\" TO CURRENT_USER;" in sql and f"GRANT ALL ON SCHEMA public TO \"{n}\";" in sql
    assert sql.startswith("\\set ON_ERROR_STOP on")
    run = pg.run_script(dbs, "10.1.2.3")
    assert "psql \"$(cat /work/admin_url)\" -q -f /work/script.sql" in run
    assert "pg_isready -q -h 10.1.2.3 -p 5432 && break" in run.split("psql")[0]    # the endpoint answers first
    assert "user=openfga dbname=openfga sslmode=require" in run and "probe ok openfga" in run
    assert "pw-" not in run
    v = pg.scram_verifier("x", salt=b"0123456789abcdef")
    assert v == pg.scram_verifier("x", salt=b"0123456789abcdef") and v != pg.scram_verifier("y", salt=b"0123456789abcdef")


def test_the_job_is_pinned_runs_once_and_cleans_itself_up():
    job = pg.job_manifest()
    c = job["spec"]["template"]["spec"]["containers"][0]
    assert re.fullmatch(r"docker\.io/library/postgres:17\.\d+@sha256:[0-9a-f]{64}", c["image"])
    assert job["spec"]["backoffLimit"] == 0 and job["spec"]["ttlSecondsAfterFinished"] == 3600
    assert c["command"] == ["sh", "/work/run.sh"]
    assert job["spec"]["template"]["spec"]["volumes"][0]["secret"]["secretName"] == pg.WORK_SECRET
    assert pg.probed("x\nprobe ok kobo\nprobe ok bab\n") == {"kobo", "bab"}


def test_urls_follow_each_apps_scheme_and_the_instance_name_is_kept(tmp_path):
    s = _stack([BAB], postgres={})
    assert pg.url_for(s.apps[0].database("bab"), "10.1.2.3", "p@w") == \
        "postgresql+psycopg://bab:p%40w@10.1.2.3:5432/bab?sslmode=require"
    assert pg.admin_url("h", "s") == "postgresql://postgres:s@h:5432/postgres?sslmode=require"
    assert pg.host_of("postgresql://a:b@10.0.0.9:5432/postgres?sslmode=require") == "10.0.0.9"
    name = pg.instance_name("gojira-sandbox", tmp_path)
    assert re.fullmatch(r"gojira-sandbox-pg-[a-z0-9]{6}", name) and name == pg.instance_name("gojira-sandbox", tmp_path)
    env = pg.terraform_env(s, tmp_path)
    assert env["TF_VAR_postgres"] == "true" and env["TF_VAR_postgres_instance"] == pg.instance_name("c", tmp_path)
    assert env["TF_VAR_postgres_tier"] == "db-g1-small" and env["TF_VAR_postgres_version"] == "POSTGRES_17"
    assert env["TF_VAR_postgres_admin_password"] == (tmp_path / ".generated" / pg.ADMIN_TAG).read_text()
    assert pg.terraform_env(_stack([{**KOBO, "databases": []}]), tmp_path) == {}
    assert pg.terraform_env(_stack([BAB], postgres={"provider": "existing"}), tmp_path) == {}


# --- the step ---------------------------------------------------------------

def test_a_fresh_install_writes_the_admin_secret_runs_the_job_and_hands_each_app_its_address(tmp_path):
    k = _kubectl(log="CREATE ROLE\nprobe ok kobo\nprobe ok bab\nprobe ok openfga\n")
    inst, lines, waits = _installer(tmp_path, _stack([KOBO, BAB], postgres={}), k, _env(tmp_path))
    report = inst.install()
    # the admin address first, from the env file's host and this machine's password
    admin = k.secrets[("postgres", "postgres-admin")]["url"]
    pw = (tmp_path / ".generated" / "postgres-admin").read_text()
    assert admin == f"postgresql://postgres:{pw}@10.1.2.3:5432/postgres?sslmode=require"
    # then one Job, after the work Secret, before any app
    i_work = k.calls.index("secret:postgres/postgres-work")
    i_job = k.calls.index("job:postgres/postgres-databases")
    assert i_work < i_job < k.calls.index("secret:kobo/kobo-config")
    assert k.manifests[0]["kind"] == "Job"   # the work Secret went through apply_secret, the Job through apply_manifest
    assert "delete:secret:postgres/postgres-work" in k.calls and "delete:job:postgres/postgres-databases" in k.calls
    # each app reads its own address, in its own scheme, with its own password
    kobo_cfg = yaml.safe_load(k.secrets[("kobo", "kobo-config")]["config.yaml"])
    pw_kobo = (tmp_path / ".generated" / "postgres-kobo").read_text()
    assert kobo_cfg["db_url"] == f"postgresql://kobo:{pw_kobo}@10.1.2.3:5432/kobo?sslmode=require"
    pw_bab = (tmp_path / ".generated" / "postgres-bab").read_text()
    assert k.secrets[("bab", "bab-secrets")]["BAB_DATABASE_URL"] == f"postgresql+psycopg://bab:{pw_bab}@10.1.2.3:5432/bab?sslmode=require"
    assert k.secrets[("bab", "openfga-secrets")]["OPENFGA_DATASTORE_URI"].startswith("postgres://openfga:")
    assert pw_kobo != pw_bab
    # the page's words
    assert "postgres: admin address written to postgres/postgres-admin (10.1.2.3)" in report.done
    assert "postgres: database kobo ready (user kobo signed in and made a table)" in report.done
    assert "postgres: database openfga ready (user openfga signed in and made a table)" in report.done
    assert "== postgres" in lines
    assert not any("pw" in w and pw in w for w in waits) and all(pw_kobo not in ln for ln in lines)


def test_without_the_block_nothing_of_postgres_runs_and_the_token_is_the_file(tmp_path):
    k = _kubectl()
    inst, lines, _ = _installer(tmp_path, _stack([{**KOBO, "databases": []}]), k)
    inst.install()
    assert "== postgres" not in lines and not any(c.startswith(("job:", "secret:postgres/")) for c in k.calls)
    assert yaml.safe_load(k.secrets[("kobo", "kobo-config")]["config.yaml"])["db_url"] == "sqlite:////data/kobo.db"


def test_the_step_waits_on_the_job_and_says_so_and_a_probe_that_never_answers_stops_the_run(tmp_path):
    k = _kubectl(log="probe ok kobo\n")
    k.job_states = ["", "", "complete"]
    inst, _, waits = _installer(tmp_path, _stack([KOBO, BAB], postgres={}), k, _env(tmp_path))
    with pytest.raises(ToolError, match=r"postgres: bab, openfga: the new user could not sign in and make a table"):
        inst.install()
    assert any(w.startswith("postgres: making the databases kobo, bab, openfga on 10.1.2.3") for w in waits)
    assert "delete:secret:postgres/postgres-work" in k.calls      # the work Secret never outlives the step
    # psql's own refusal is the sentence
    k2 = _kubectl(log='psql:/work/script.sql:3: ERROR:  permission denied to create role\n')
    k2.job_states = ["failed"]
    inst2, _, _ = _installer(tmp_path, _stack([KOBO], postgres={}), k2, _env(tmp_path))
    with pytest.raises(ToolError, match=r"making kobo failed; psql said: psql:/work/script.sql:3: ERROR:  permission denied"):
        inst2.install()


def test_a_database_whose_app_already_holds_the_address_is_left_alone(tmp_path):
    k = _kubectl(log="probe ok bab\nprobe ok openfga\n")
    k.secrets[("kobo", "kobo-config")] = {"config.yaml": "db_url: postgresql://kobo:old@10.1.2.3:5432/kobo"}
    inst, _, _ = _installer(tmp_path, _stack([KOBO, BAB], postgres={}), k, _env(tmp_path))
    report = inst.install()
    assert "postgres: kobo: its app already holds the address; left as it is" in report.done
    work = k.manifests  # only the Job went through apply_manifest; the work Secret's keys say which databases
    assert work[0]["kind"] == "Job"
    assert not (tmp_path / ".generated" / "postgres-kobo").exists()     # no password made for it
    assert (tmp_path / ".generated" / "postgres-bab").exists()
    assert k.secrets[("kobo", "kobo-config")]["config.yaml"].endswith("/kobo")   # untouched


def test_the_gcp_provider_needs_the_host_the_install_gojira_press_wrote(tmp_path):
    inst, _, _ = _installer(tmp_path, _stack([KOBO], postgres={}), _kubectl(), _env(tmp_path, host=""))
    with pytest.raises(ToolError, match=r"names no database host; Install Gojira makes the server"):
        inst.install()
    inst, _, _ = _installer(tmp_path, _stack([KOBO], postgres={}), _kubectl(), env_file=None)
    with pytest.raises(ToolError, match=r"the env file.*names no database host"):
        inst.install()


def test_an_existing_server_is_named_by_a_secret_the_operator_writes(tmp_path):
    inst, _, _ = _installer(tmp_path, _stack([KOBO], postgres={"provider": "existing"}), _kubectl())
    with pytest.raises(ToolError, match=r"provider existing.*postgres/postgres-admin.*create secret generic postgres-admin"):
        inst.install()
    k = _kubectl(log="probe ok kobo\n")
    k.secrets[("postgres", "postgres-admin")] = {"url": "postgresql://admin:s3cret@db.example.net:5432/postgres?sslmode=require"}
    inst, _, _ = _installer(tmp_path, _stack([KOBO], postgres={"provider": "existing"}), k)
    report = inst.install()
    assert "postgres: server db.example.net" in report.done
    assert "@db.example.net:5432/kobo" in yaml.safe_load(k.secrets[("kobo", "kobo-config")]["config.yaml"])["db_url"]
    assert not (tmp_path / ".generated" / "postgres-admin").exists()   # no admin password of ours


def test_a_password_made_elsewhere_cannot_be_invented(tmp_path):
    k = _kubectl(log="probe ok kobo\n")
    # kobo's Secret exists (another machine made the database), but a second Secret of
    # kobo's that needs the same address does not
    k.secrets[("kobo", "kobo-config")] = {"config.yaml": "x"}
    kobo = {**KOBO, "secrets": {**KOBO["secrets"], "kobo-extra": {"DB": "database-url:kobo"}}}
    inst, _, _ = _installer(tmp_path, _stack([kobo], postgres={}), k, _env(tmp_path))
    with pytest.raises(ToolError, match=r"the password for database kobo is not on this machine"):
        inst.install()


# --- the Check page -----------------------------------------------------------

def test_the_check_row_says_who_makes_the_server_and_whether_it_is_there(tmp_path):
    f = tmp_path / "stack.yaml"
    f.write_text("x: y")
    s = _stack([KOBO, BAB], postgres={})
    rows = check_postgres(s, Target(stack_file=f, env_file=None))
    assert rows[0].what == "postgres" and rows[0].status == "fail" and "GOJIRA_TERRAFORM=1" in rows[0].detail
    rows = check_postgres(s, Target(stack_file=f, env_file=_env(tmp_path, host="")))
    assert rows[0].status == "warn" and "Install Gojira makes it" in rows[0].detail and "db-g1-small" in rows[0].detail
    rows = check_postgres(s, Target(stack_file=f, env_file=_env(tmp_path)))
    assert rows[0].status == "ok" and "answers at 10.1.2.3" in rows[0].detail
    assert [r.what for r in rows[1:]] == ["kobo: database kobo", "bab: database bab", "bab: database openfga"]
    assert rows[1].status == "ok" and "Secret kobo-config" in rows[1].detail
    assert "Secret openfga-secrets" in rows[3].detail
    rows = check_postgres(_stack([KOBO], postgres={"provider": "existing"}), Target(stack_file=f))
    assert rows[0].status == "ok" and "create secret generic postgres-admin" in rows[0].detail
    orphan = {**BAB, "secrets": {"bab-secrets": {"BAB_DATABASE_URL": "database-url:bab"}}}
    rows = check_postgres(_stack([orphan], postgres={}), Target(stack_file=f, env_file=_env(tmp_path)))
    assert rows[2].what == "bab: database openfga" and rows[2].status == "warn" and "no Secret of bab reads it" in rows[2].detail
    assert check_postgres(_stack([{**KOBO, "databases": []}]), Target(stack_file=f)) == []


def test_the_rows_sit_under_the_cluster_heading():
    from stack.ui import check_section
    assert check_section("postgres", ["kobo"]) == "The cluster"
    assert check_section("kobo: database kobo", ["kobo"]) == "kobo"


# --- terraform ------------------------------------------------------------------

def test_the_stacks_terraform_file_goes_beside_gojiras_into_the_installs_directory(tmp_path):
    cache = tmp_path / "cache"
    release = cache / "v1.10.6"
    (release / "terraform").mkdir(parents=True)
    (release / "terraform" / "main.tf").write_text("# gojira")
    d, _ = remove.terraform_dir(tmp_path / "profile", release, cache, "p", "c")
    assert (d / "main.tf").read_text() == "# gojira"
    tf = (d / "postgres.tf").read_text()
    assert tf == (pg.TERRAFORM_FILES / "postgres.tf").read_text()
    # everything behind the one variable; the password never in plan or state
    assert 'variable "postgres"' in tf and tf.count("var.postgres ? 1 : 0") >= 5
    assert "ephemeral   = true" in tf and "password_wo" in tf
    flat = " ".join(tf.split())
    assert 'edition = "ENTERPRISE"' in flat and "ipv4_enabled = false" in flat
    # reached through a Private Service Connect endpoint, never a peering (Cloud SQL would not let it go at Remove)
    assert "psc_enabled = true" in flat and "google_compute_forwarding_rule" in tf and "google_compute_address" in tf
    assert "service_networking" not in tf and "VPC_PEERING" not in tf and "private_network" not in tf
    assert "output \"postgres_host\"" in tf and "google_compute_address.postgres[0].address" in tf
    assert "deletion_protection = false" in tf and 'output "postgres_host"' in tf


# --- the page ---------------------------------------------------------------------

def _site(tmp_path, monkeypatch, *, provider="gcp"):
    """A profile on a stack file with the block, a fake Gojira release with a
    fake install.sh and uninstall.sh, a kubectl fake that says Gojira is up."""
    from fastapi.testclient import TestClient

    from stack import ui as _ui
    from stack.runs import Runner
    from tests.fakes import FakeGcloud
    from tests.test_remove import _fake_uninstall, _state

    monkeypatch.setenv("STACK_CACHE", str(tmp_path / "cache"))
    repo = _state(tmp_path / "cache" / "gojira", "v1.10.6", "p", "c")
    _fake_uninstall(repo)
    (repo / "scripts" / "install.sh").write_text("#!/usr/bin/env bash\necho \"install: postgres=${TF_VAR_postgres:-}"
                                                 " tier=${TF_VAR_postgres_tier:-} pw=${TF_VAR_postgres_admin_password:+set}\"\nexit 0\n")
    (repo / "terraform").mkdir(exist_ok=True)
    (repo / "terraform" / "main.tf").write_text("# gojira")
    root = Path(__file__).parent.parent
    stack_file = tmp_path / "stack.yaml"
    text = (root / "examples" / "stack-trial.yaml").read_text()
    text = text.replace("apps:", f"postgres:\n  provider: {provider}\napps:", 1).replace(
        "  - name: kobo\n", "  - name: kobo\n    databases: [{name: kobo}]\n", 1)
    stack_file.write_text(text)
    env = tmp_path / "gojira.env"
    env.write_text("PROJECT=p\nCLUSTER=c\nREGION=us-central1\nGOJIRA_TERRAFORM=1\n")
    (tmp_path / "kubeconfig").write_text("")
    k = FakeKubectl(ready={"gojira": (1, 1)})
    k.ns_set.add("gojira")
    k.configmaps[("gojira", "gojira-install")] = {"GOJIRA_VERSION": "v1.10.6"}
    runner = Runner()
    app = _ui.make_app(tmp_path / "p.yaml", runner, perform=lambda *a, **kw: None, preflight=lambda s, t: [],
                       kubectl=lambda **kw: k, github=lambda **kw: FakeGitHub(), gcloud=lambda **kw: FakeGcloud(),
                       latest=lambda: "v1.10.6")
    site = TestClient(app)
    site.post("/profiles", data={"name": "t", "stack_file": str(stack_file), "env_file": str(env),
                                 "kubeconfig": str(tmp_path / "kubeconfig"), "gcp_project": "p",
                                 "region": "us-central1", "cluster": "c"})
    site.runner, site.env, site.stack_dir = runner, env, stack_file.parent
    return site


def _wait(run, seconds=20):
    import time
    deadline = time.monotonic() + seconds
    while run.finished is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert run.finished is not None


def test_install_gojira_passes_the_servers_variables_and_writes_its_address_into_the_env_file(tmp_path, monkeypatch):
    from stack import ui as _ui
    site = _site(tmp_path, monkeypatch)
    asked = []
    monkeypatch.setattr(_ui, "_terraform_output", lambda tf_dir, name, env: asked.append((tf_dir, name)) or "10.9.8.7")
    site.post("/p/t/install-gojira", follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    text = "\n".join(ln.text for ln in run.lines)
    assert "install: postgres=true tier=db-g1-small pw=set" in text      # in the environment, never on a line
    assert (site.stack_dir / ".generated" / "postgres-admin").exists()
    assert "with the stack's Postgres: a managed Postgres 17 (db-g1-small) named c-pg-" in text
    assert asked and asked[0][1] == "postgres_host" and asked[0][0] == site.env.parent / "terraform"
    assert "POSTGRES_HOST=10.9.8.7" in site.env.read_text()
    assert "answers at 10.9.8.7 (written into the env file as POSTGRES_HOST)" in text
    assert (site.env.parent / "terraform" / "postgres.tf").exists()       # the stack's file went in beside Gojira's
    assert run.ok


def test_install_gojira_stops_when_terraform_made_no_server(tmp_path, monkeypatch):
    from stack import ui as _ui
    site = _site(tmp_path, monkeypatch)
    monkeypatch.setattr(_ui, "_terraform_output", lambda tf_dir, name, env: "")
    site.post("/p/t/install-gojira", follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert run.ok is False and "terraform made no Postgres: its output postgres_host is empty" in \
        "\n".join(ln.text for ln in run.lines)
    assert "POSTGRES_HOST" not in site.env.read_text()


def test_the_remove_card_and_run_say_what_becomes_of_the_server(tmp_path, monkeypatch):
    site = _site(tmp_path, monkeypatch)
    page = site.get("/p/t").text
    assert "and the database\n      server with everything kobo kept in it" in page
    site.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run = site.runner.runs[1]
    _wait(run)
    assert any("the database server goes in the terraform step below, with everything kobo kept in it"
               in ln.text for ln in run.lines)
    site2 = _site(tmp_path / "two", monkeypatch, provider="existing")
    assert "Your own database server is not touched" in site2.get("/p/t").text
    site2.post("/p/t/remove", data={"confirm": "c"}, follow_redirects=False)
    run2 = site2.runner.runs[1]
    _wait(run2)
    warn = [ln.text for ln in run2.lines if ln.level == "warn"]
    assert warn and 'DROP DATABASE "kobo"; DROP USER "kobo";' in warn[0]
