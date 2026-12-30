"""The Postgres piece (stack#42): what the installer makes of a `postgres:` block.

One contract, whatever the provider: the Secret `postgres-admin` in the
namespace `postgres` holds an admin address (key `url`) to a server the
cluster reaches on 5432. Provider `gcp` fills it from the install's own
terraform (`terraform/postgres.tf`, copied beside Gojira's files into the
install's TF_DIR and applied by the same Install Gojira press) and a password
this machine generated; provider `existing` is a Secret the operator wrote.
From there the run makes each app's database and user with one Job in that
namespace and writes each address where the app reads it.

The Job's SQL carries SCRAM verifiers, never passwords (the server could log a
statement; it cannot log what it never saw). Each database is probed as its
new user before the run goes on: a user who can sign in and make a table is
the only proof that counts (Postgres 15 and later give a new user nothing in
`public` by default, which a hand install missed once).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import shlex
from pathlib import Path
from urllib.parse import quote, urlsplit

from stack.generated import generated, kept
from stack.model import App, Database, Postgres, Stack

NAMESPACE = "postgres"
ADMIN_SECRET = "postgres-admin"          # key url: the admin address
WORK_SECRET = "postgres-work"            # the Job's script and probe passwords, deleted after
JOB = "postgres-databases"
HOST_KEY = "POSTGRES_HOST"               # written into the install's env file by Install Gojira
ADMIN_TAG = "postgres-admin"             # .generated/<tag>: the admin password (gcp)
SUFFIX_TAG = "postgres-instance-suffix"  # .generated/<tag>: the instance name's tail (gcp)
# A fixed image: the Job runs psql and nothing else. Pinned by digest, as every
# image the stack deploys is. docker.io/library/postgres:17.12, linux/amd64+arm64.
PSQL_IMAGE = "docker.io/library/postgres:17.12@sha256:00bac32e99d4924150fa2a55aa5ae7ef0cea493b04f9484af55219ca20152a57"
PROBE = re.compile(r"(?m)^probe ok (\S+)$")

TERRAFORM_FILES = Path(__file__).parent / "terraform"


def password_tag(db: str) -> str:
    return f"postgres-{db}"


def instance_name(cluster: str, stack_dir: Path) -> str:
    """`<cluster>-pg-<6 hex>`: a managed instance's name cannot be used again for
    about a week after it is deleted, and a reinstall into the same project is
    exactly what a trial does. The tail is made once per stack directory."""
    suffix = kept(stack_dir, SUFFIX_TAG) or generated(stack_dir, SUFFIX_TAG, 3)
    tail = re.sub(r"[^a-z0-9]", "", suffix.lower())[:6].ljust(6, "0")
    return f"{cluster}-pg-{tail}"[:98]


def terraform_env(stack: Stack, stack_dir: Path) -> dict[str, str]:
    """The TF_VAR_* the Install Gojira press passes alongside Gojira's own, so
    `terraform/postgres.tf` makes the server with the cluster. Empty when the
    block is absent or the provider is not gcp: the file then makes nothing.
    The admin password is an ephemeral variable: terraform never keeps it in
    the plan or the state."""
    pg = stack.postgres
    if pg is None or pg.provider != "gcp":
        return {}
    return {
        "TF_VAR_postgres": "true",
        "TF_VAR_postgres_instance": instance_name(stack.cluster.name, stack_dir),
        "TF_VAR_postgres_tier": pg.tier,
        "TF_VAR_postgres_version": f"POSTGRES_{pg.version}",
        "TF_VAR_postgres_admin_password": generated(stack_dir, ADMIN_TAG, 24),
    }


def admin_url(host: str, password: str, user: str = "postgres") -> str:
    return f"postgresql://{user}:{quote(password, safe='')}@{host}:5432/postgres?sslmode=require"


def host_of(url: str) -> str:
    """The host a database address names."""
    return urlsplit(url).hostname or ""


def url_for(db: Database, host: str, password: str) -> str:
    return f"{db.scheme}://{db.name}:{quote(password, safe='')}@{host}:5432/{db.name}?sslmode=require"


def sqlite_url(app: App) -> str:
    """What `{database_url}` says for an app that asks for no database: the file
    on its own volume, named after it (kobo.db, sero.db, gojira.db)."""
    return f"sqlite:////data/{app.name}.db"


def wanted(stack: Stack) -> list[tuple[App, Database]]:
    return [(app, db) for app in stack.apps for db in app.databases]


def scram_verifier(password: str, salt: bytes | None = None, rounds: int = 4096) -> str:
    """The SCRAM-SHA-256 verifier Postgres stores for `password`: what psql's
    `\\password` sends, so the password itself never travels in a statement."""
    salt = salt or os.urandom(16)
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    stored = hashlib.sha256(hmac.new(salted, b"Client Key", "sha256").digest()).digest()
    server = hmac.new(salted, b"Server Key", "sha256").digest()
    b = lambda x: base64.b64encode(x).decode()  # noqa: E731
    return f"SCRAM-SHA-256${rounds}:{b(salt)}${b(stored)}:{b(server)}"


def sql_for(databases: list[Database], passwords: dict[str, str]) -> str:
    """One psql script, idempotent: a user and a database of each name, the
    database owned by its user (the admin joins the role first: Postgres 17
    lets a non-superuser give a database to a role only as its member), and
    the `public` schema granted to it (Postgres 15 and later, and the managed
    services, give a new user nothing there). Names are DNS labels by the
    model, quoted anyway."""
    out = ["\\set ON_ERROR_STOP on"]
    for db in databases:
        n, v = db.name, scram_verifier(passwords[db.name])
        out += [
            f"SELECT 'CREATE USER \"{n}\"' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{n}') \\gexec",
            f"ALTER USER \"{n}\" PASSWORD '{v}';",
            f"GRANT \"{n}\" TO CURRENT_USER;",
            f"SELECT 'CREATE DATABASE \"{n}\" OWNER \"{n}\"' WHERE NOT EXISTS "
            f"(SELECT FROM pg_database WHERE datname = '{n}') \\gexec",
            f"\\c {n}",
            f"GRANT ALL ON SCHEMA public TO \"{n}\";",
            "\\c postgres",
        ]
    return "\n".join(out) + "\n"


def run_script(databases: list[Database], host: str) -> str:
    """The shell the Job runs: the SQL as the admin, then one probe per database
    as its new user (sign in, make a table, drop it), each ending in a line the
    installer reads. Passwords come from files, never from the command line."""
    # The server's endpoint can take a minute to answer after it is made (a
    # Private Service Connect endpoint accepts a little after terraform returns):
    # wait for it, up to two minutes, before the first psql.
    lines = ["set -eu",
             "export PGCONNECT_TIMEOUT=20",
             f"for i in $(seq 1 24); do pg_isready -q -h {shlex.quote(host)} -p 5432 && break; sleep 5; done",
             'psql "$(cat /work/admin_url)" -q -f /work/script.sql']
    for db in databases:
        n = db.name
        conn = shlex.quote(f"host={host} port=5432 user={n} dbname={n} sslmode=require")
        lines.append(f'PGPASSWORD="$(cat /work/{n}.password)" psql {conn} -At -v ON_ERROR_STOP=on '
                     f"-c 'CREATE TABLE _stack_probe (i int); DROP TABLE _stack_probe;' -c \"SELECT 'probe ok {n}'\"")
    return "\n".join(lines) + "\n"


def work_secret(databases: list[Database], passwords: dict[str, str], admin: str, host: str) -> dict[str, str]:
    data = {"admin_url": admin, "script.sql": sql_for(databases, passwords), "run.sh": run_script(databases, host)}
    for db in databases:
        data[f"{db.name}.password"] = passwords[db.name]
    return data


def job_manifest() -> dict:
    """The Job: psql from a pinned image, the work Secret mounted, no retries
    (a refusal is read, not repeated), gone with its pod an hour after it ends
    even if the run never got to delete it."""
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": JOB, "namespace": NAMESPACE},
        "spec": {
            "backoffLimit": 0, "ttlSecondsAfterFinished": 3600,
            "template": {
                "metadata": {"labels": {"app.kubernetes.io/name": JOB}},
                "spec": {
                    "restartPolicy": "Never",
                    "containers": [{
                        "name": "psql", "image": PSQL_IMAGE,
                        "command": ["sh", "/work/run.sh"],
                        "volumeMounts": [{"name": "work", "mountPath": "/work", "readOnly": True}],
                        "resources": {"requests": {"cpu": "250m", "memory": "256Mi"},
                                      "limits": {"memory": "256Mi"}},
                    }],
                    "volumes": [{"name": "work", "secret": {"secretName": WORK_SECRET, "defaultMode": 0o400}}],
                },
            },
        },
    }


def probed(log: str) -> set[str]:
    """The databases the Job's log says answered their probe."""
    return set(PROBE.findall(log))


def tail(log: str, n: int = 4) -> str:
    """psql's own last lines, for the stop sentence."""
    return " | ".join(ln.strip() for ln in log.strip().splitlines()[-n:] if ln.strip())[:500]


def existing_hint() -> str:
    return (f"kubectl -n {NAMESPACE} create secret generic {ADMIN_SECRET} "
            "--from-literal=url='postgresql://<admin>:<password>@<host>:5432/postgres?sslmode=require'")


def words_for(pg: Postgres, instance: str) -> str:
    """The provider in a sentence, for the Check page and the Remove card."""
    if pg.provider == "gcp":
        return f"a managed Postgres {pg.version} ({pg.tier}) named {instance}, private address only, made with the cluster"
    return f"a Postgres you already have, named by the Secret {NAMESPACE}/{ADMIN_SECRET}"
