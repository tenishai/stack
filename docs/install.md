# Installing the stack

From an empty Google Cloud project to a room that makes agents, in order. (A
room is one kobo install, set up for one organisation.) Every
step says what it needs from you and what it leaves behind. Most of it is one
command; the pauses are where only you can act (a GitHub App, an approval).
The file you drive it with is [examples/stack.yaml](../examples/stack.yaml):
every app from a published image, deployed by Gojira from its contract (no repository of yours).

**Two ways in.** Adding a profile asks one question: try it without GitHub, or
use your GitHub organization. Without GitHub, the profile reads
[examples/stack-trial.yaml](../examples/stack-trial.yaml): no organization, no
GitHub App, no repository made, and the page asks three things instead of four
and skips step 3. You get the room, its catalog and its personas; agents the
room makes still need GitHub (see [Without GitHub](#without-github-the-trial)).
With your organization, every step below applies. The form picks the trial
unless you choose your organization.

## What you end up with

| On the cluster | What it is | Where it came from |
|---|---|---|
| Gojira | the deploy platform: it takes a repo (or an image) and runs it with an identity, a namespace, probes, sizing | [tenishai/gojira](https://github.com/tenishai/gojira), installed by its own `make install` |
| litellm | the model proxy in front of Vertex AI | `ghcr.io/tenishai/litellm-deploy` |
| cabal | the switchboard: agents and the room reach each other through it | `ghcr.io/tenishai/cabal` |
| liminal | the tool gateway: agents reach vendors (GitHub, Datadog, the web) through it, with credentials cabal holds | `ghcr.io/tenishai/liminal` |
| kobo | the room: a web UI where people make and talk to agents | `ghcr.io/tenishai/kobo` |

No app gets a repository. The installer sends Gojira each app's contract (the
upstream's `gojira.yaml` with the install's facts over it) and the upstream's own
`k8s/base` files; Gojira copies the published image into your project's own
registry and applies them. Nothing is built.

## Before you start

| You need | Notes |
|---|---|
| A GCP project with billing, and Owner on it | A throwaway. Gojira's identity gets broad IAM in it, and so does the room's. Fine for a sandbox and nowhere else. |
| A GitHub organization you administer | kobo's config repo and every agent repo are created there. The apps themselves need no repository. Not for the trial. |
| `git`, `gcloud`, `kubectl`, `gh`, `terraform`, `uv`, `crane` | `gcloud components install gke-gcloud-auth-plugin` too. `crane` copies images (`brew install crane`). No Docker. |
| `gcloud` and `gh` logged in | `gcloud auth login` as the project's owner; `gh auth login` as an account that can create repos in the org. The trial needs no `gh`. |
| About an hour | Gojira's install is sixteen minutes of it; the rest is reading. |

> More than one Google account on this machine? `kubectl` caches its token per
> cluster, not per account. Give this install its own kubeconfig
> (`~/.kube-<name>/config`) and name it on the profile below.

## 1. The page

```bash
git clone https://github.com/tenishai/stack && cd stack
uv venv .venv && uv sync --locked --extra ui
.venv/bin/stack ui
```

`localhost:8097`. Add a profile: a name, the one question (without GitHub, or
with your organization), and leave the cluster on "a new cluster: this install
makes it". The one other box, your Google account, is a
pick of the accounts gcloud is logged in as, with the one it uses now picked.
Nothing else is asked. The profile reads the stack file that ships with the
installer (`examples/stack.yaml`, or `examples/stack-trial.yaml` without GitHub:
the list of apps and their images; nothing in it is edited), writes Gojira's values to `~/.config/stack/<name>/gojira.env`,
and keeps the new cluster's address in a kubeconfig of its own
(`~/.kube-<name>/config`, written when the cluster exists) so it stays out of
your other kubectl work; Profile settings can name other files later. Adding the profile fetches the
newest Gojira release (or the one the stack file names as `gojira.version`)
into `~/.cache/stack/gojira/<version>`: that is where Install Gojira runs from,
and nothing is cloned by hand. Picking an existing GKE cluster instead fills its
project, region and name on the next page.

## 2. Four things

(Three on the trial: no organization.) The profile page opens on one card: your GitHub organization (a pick of the
ones gh belongs to), your GCP project (a pick of the ones your Google account
can see), the region and the cluster name. Press **Save**. The page saves them
on the profile and writes Gojira's values file from them and from the stack
file; "What was written for Gojira" under the card shows what the file holds:

| Written | From |
|---|---|
| `PROJECT`, `REGION`, `CLUSTER`, `GOJIRA_TERRAFORM=1` | the four; terraform makes the cluster |
| `GOJIRA_GRANTABLE_ROLES` | every role an app's contract asks for, read from the upstreams' `gojira.yaml` on GitHub with the stack file's `contract:` over them |
| `GOJIRA_GRANTABLE_CLUSTER_ROLES` | every `cluster_roles` the same way (kobo's `kobo-room`) |
| `GOJIRA_ENVIRONMENT_CLUSTERS` | each environment the apps name, meaning this cluster |

The other knobs come from Gojira's `gojira.env.example` with their docs, and the
env form (the link in the strip) edits any of them. The same four fill the stack
file's `{org}`, `{project}`, `{region}` and `{cluster}` from now on, and the
kobo template's. From a terminal, `stack env examples/stack.yaml --env-file
<path> --gojira-repo ../gojira --set org=… --set project=… --set region=… --set
cluster=…` writes the same file.

## 3. The GitHub App

(Not on the trial: the page shows no card, and Gojira installs without an App.)
Gojira acts on your repos as a GitHub App, and so does the room. One App serves
both. The page shows a card with the link to create it in your organization and
the exact permissions (read from Gojira's
[github-app-setup.md](https://github.com/tenishai/gojira/blob/main/docs/github-app-setup.md)).
Install it on **all repositories** of the org: kobo's config repo does not
exist yet, and every agent the room makes is a new repo. (The apps themselves
need no repository: Gojira deploys them from their contracts.) Download the private key, put it somewhere only you read
(`chmod 600`), and type the App's id and the key's path on the card. **Done**
checks the key answers for that id and the installation covers the org, and
stores only the id and the path in the env file. The installation id is read
from GitHub when it is needed; nothing to copy.

## 4. Install Gojira

A check before this step ends "Nothing is missing. Gojira isn't installed yet,
so the apps can't be checked until it is. Next: go back to <name> and press
Install Gojira", and the button is the plain one once a check has passed.
There is no cluster yet, and the page says so: the kubeconfig has nothing to
read, and the env file says terraform owns the cluster, so the install is offered
against the project, region and cluster name you typed. **Install Gojira** runs
Gojira's `scripts/install.sh` under the env file as a run with its lines live:
terraform makes the cluster and Gojira's identity (about ten minutes) and writes
the cluster's context into your kubeconfig, Cloud Build builds Gojira, the pod
comes up, the version shows on the page. Pressing again later is how Gojira is
upgraded: when a newer release has been fetched than the one running, the page
says so beside the version, and the press installs it.

## 5. Install the stack

Press **Install all 4**. One run, the apps in the file's order; the page shows
its lines as they happen. From a terminal it is:

```bash
.venv/bin/stack install examples/stack.yaml --merge-setup-prs \
    --env-file <the env file> --set org=… --set project=… --set region=… --set cluster=…
```

What you will see, in order:

1. The cluster is registered under the name you gave (on a second press: "exists").
2. **litellm**: its namespace and Secret first, then the installer sends Gojira
   the contract (the upstream's gojira.yaml with this install's facts merged in,
   the newest release pinned) and the upstream's own k8s/base files. Gojira copies
   the image into your registry by digest, applies it and waits for the pods. No
   repository is made, no pull request, no Actions run.
3. **cabal**: the same, then the installer catches cabal's one-time bootstrap
   code from its log, logs in with it, and mints the tokens liminal and kobo
   will hold.
4. **liminal**: the same, holding its token.
5. **kobo**: the same, with the ClusterRole applied first and three Secrets; its
   config comes from the template with the four, the App's id and installation id
   and Gojira's token filled in. Then, inside the pod, the room's bootstrap
   (`python -m kobo_api.bootstrap`, the file's `setup:`) makes your org's config
   repo `<org>/kobo-config` with an `org.yaml`, the two catalog buckets, the
   skills repo with its publish workflow, and seeds the default personas — each
   step says done or skipped, and the run shows its last lines. The room reads
   the org config at start, so the run restarts it and waits for the pod again.
6. **Open kobo**: the run's last card. The button port-forwards the room's
   Service to `localhost:8090` on this machine and opens it; the same command
   is printed for a terminal (`kubectl -n kobo port-forward svc/kobo 8090:80`).
   The profile page carries the button beside the app from then on.

Rerunning is safe: every step reads before it writes, and a second run says
"exists" down the list; kobo's bootstrap is skipped on a rerun of the whole
file (tick kobo to run it again — it is idempotent, but the restart is not
nothing). Two pauses are yours:

- **A setup PR your org's rules will not let the installer merge** (a required
  review): the run says so with the link and waits; approve it and the run
  continues on its own.
- **A deploy that fails on a fresh identity**: Google IAM takes about a minute
  to make a new service account usable; the installer retries once by itself.
  A second failure stops with the Actions URL.

## 6. The acceptance

`http://localhost:8090`. Create an agent: the room writes its repo in your org,
Gojira deploys it, and it answers in the room's chat. That is the acceptance.

## Without GitHub (the trial)

`examples/stack-trial.yaml` says `github: false`, and everything follows from it:

- The page asks three things (project, region, cluster) and shows no App card.
  The env file is written with no App, and Gojira installs without one
  (Gojira v1.9.0 and later; an older release stops at "GOJIRA_GITHUB_APP_ID is
  required"). Gojira's Connect page then takes contracts only.
- Check has one GitHub row, "none", and needs no `gh`: the apps' upstream files
  (`gojira.yaml`, `k8s/base`) are read anonymously from their public repos.
- kobo runs on its own config, with no organization, config repo or skills repo.
  Its bootstrap makes the two buckets and seeds the personas, and skips the
  GitHub steps (`github_org: ""`; tenishai/kobo#656, in the kobo release after 0.3.104).

- The room makes agents with no repository: it composes each agent's files,
  publishes them to a registry in your project and hands Gojira the agent's
  contract (`delivery_backend: gojira`; kobo 0.3.109 and later). The run asks
  the room for the sample agent `onigiri` once the room is up (`agents:` in the
  trial file) and ends when it answers, so the room opens with someone to talk
  to. Create in the room makes the next one the same way.

To go on to the full shape, add a second profile with your organization.

## Postgres for the apps

Off by default: each app keeps its records in a SQLite file on its own volume,
and for one person that is the right shape (one pod, nothing else to run). A
team's room wants a database: two serving pods and a worker, a restart with no
gap, backups you did not write. The stack file's `postgres:` block is that, as
one optional piece; uncomment it in `examples/stack.yaml` together with the
`databases:` line on kobo.

```yaml
postgres:
  provider: gcp            # or existing
apps:
  - name: kobo
    databases: [{name: kobo}]
```

What happens, in order:

1. **Install Gojira** makes the server with the cluster: a managed Postgres 17
   (the smallest size that fits the room and its services; `tier:` picks
   another), no public address: the apps reach it through a private endpoint in
   the cluster's network, TLS required, daily backups with seven days of
   point-in-time recovery. The endpoint's address goes into the env file as
   `POSTGRES_HOST`, and the run says so. The admin password is generated into
   `.generated/postgres-admin` beside the stack file (mode 600) and reaches
   terraform as an ephemeral variable: never in the plan, never in the state.
   The server's name ends in a short suffix made once per stack directory,
   because a deleted instance's name is blocked for about a week and a trial
   reinstalls into the same project.
2. **Check** has a `postgres` row under The cluster saying who makes the server
   and whether it is there yet, and one `<app>: database <name>` row per database.
3. **Install** starts with the piece, before any app: the admin address is
   written to the Secret `postgres/postgres-admin`, then one Job in that
   namespace (psql, from a pinned image) makes a user and a database of each
   name, the database owned by its user and the `public` schema granted to it
   (Postgres 15 and later give a new user nothing there), and signs in as each
   new user to make and drop a table. The SQL carries password verifiers, not
   passwords. Each database is then an address: kobo's goes into its config
   through `{database_url}` in the template; another app's goes into a Secret
   value through `database-url:<name>`, in that app's own URL scheme
   (`scheme:` on the database). A database whose app already holds a Secret
   with its address is left alone, password and all.
4. **Remove** takes the server down with the cluster, backups included; the
   card says so.

**A server you already have.** `provider: existing`: before Install, put an
admin address in the Secret yourself:

```bash
kubectl -n postgres create secret generic postgres-admin \
  --from-literal=url='postgresql://<admin>:<password>@<host>:5432/postgres?sslmode=require'
```

(`kubectl create namespace postgres` first.) The admin must be allowed to
create roles and databases. Everything from step 3 on is the same, and Remove
does not touch your server: the run prints the `DROP` lines for what it made.

**Not in this piece yet:** moving an install that already runs on a file (kobo
and sero ship copy tools; the step refuses to touch an app whose Secret exists,
so the move is yours for now), Gojira's own records (its Secret must exist before
Gojira first boots), kobo on two pods and a worker (which needs the database and
is the next step), and a server inside the cluster for a cluster with no managed
database.

## Who may reach the room

Nobody but you, in this shape. The room has no public address and no sign-in:
the Open button's port-forward is the only way in, and only someone who can run
kubectl against your cluster can open it. The template says this open room is on
purpose (`allow_unauthenticated: true`; without it kobo refuses to boot a room
with no sign-in), and the page says the same in words under kobo's row. An open
room cannot tell callers apart, so the template names the Google account you
installed as the room's one person (`home_person`): every request is yours, you
see the Admin section, and agents are made by you rather than by "Unknown". The
same account is written in as the room's first operator, for the day it signs
people in.

Give the room a sign-in before you give it a public address. kobo signs people in
itself with an OpenID provider (`sign_in:` in its config; kobo's
docs/operating.md has the setup) or trusts an identity proxy in front of it
(`iap_audience`; Gojira's install guide shows a front door with Identity-Aware
Proxy). Either way, drop `allow_unauthenticated` from the template, keep an
operator named, and press Install on kobo.

## Upgrading

Open the app on Gojira's page, pick the release, press *Upgrade to*. Gojira
copies the image into the install's registry, writes the pin into the contract
it holds, applies, waits for the roll and records who pressed; nothing of yours
runs in GitHub Actions and nothing is installed on the laptop. The stack
file carries no version, so there is nothing in it to bring up to date
afterwards, and a later Install press keeps the pin Gojira holds. The
UI's release picker and `stack upgrade stack.yaml <app> --to <tag>` are the same
press from this machine. To hold an app at a release on purpose, give it
`version: <tag>` in the stack file: Install writes that one. See the README.

## Removing it

On the install's page, under History, **Remove this install**: type the
cluster name and press **Remove everything**. One run, about ten minutes:
the room's agent files in the registry and its buckets go first (the two
things only the stack knows), then Gojira's own uninstall with `--purge`
removes the apps with their identities and data, the agents the room made,
Gojira, the cluster, the identity pool and the image registry, and ends with
a sweep of the project that lists anything still there. The project itself,
the services it has turned on, and anything else in it stay. With the Postgres
piece on `provider: gcp`, the database server, its endpoint and its backups go
in the same terraform step as the cluster; on `provider: existing`, your server
is not touched and the run prints the `DROP` lines. The run ends green only when
the sweep lists nothing and terraform's state holds nothing; otherwise it says
what is still there and why, and the install's page keeps offering Remove.
Then **Remove profile** forgets the install on this machine.

From a terminal it is `TF_DIR=~/.config/stack/<name>/terraform make uninstall
ARGS="--purge --yes"` in any fetched Gojira checkout (`~/.cache/stack/gojira/<version>`):
terraform's state for the install lives beside its env file, plus the buckets
and the registry's `bundles/` by hand. kobo's config repo, in the GitHub shape, stays yours to delete.
