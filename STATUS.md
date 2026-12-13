# STATUS

Handoff 01 (ui-increment-2): slices 1–3 done. Slice 3 (criteria 2, 4):
Check on an empty cluster + Install Gojira. Ember 09, 10, 11 all applied —
the 11 round re-proved the install/check fixes on a real cluster and found
two live defects 5e4e998 still carried (both now fixed, plus mypy in the gate).

## Done
- **Image apps without a deploy repo** (2026-12-13, Ember; tenishai/gojira#198
  increment 1 + base files, Gojira v1.8.1). `App.from_contract` (image, no
  deploy_repo); `Installer.install_from_contract` (namespace → cluster objects →
  configmaps → Secrets → `connect_contract` → `wait_provisioned` → `wait_ready` →
  bootstrap/setup); `contract_for` = `deploy_repo_files` minus Gojira-generated
  base files and the kustomization; `connect_contract` sends a changed contract
  or file set with `set_contract`, else provisions only when failed or named;
  `_upgrade_from_contract` reads the pin from `GojiraClient.contract_of`.
  `HttpGojira.connect_contract/contract_of/set_contract`; `KubectlClient.ensure_namespace`;
  preflight says "no repository". `examples/stack.yaml` has no deploy repos.
  tests/test_from_contract.py (7; the branch and the secrets-first order each
  mutation-checked). Proven on dev with Gojira alone (hello-contract, 2026-12-13);
  the stack run against it waits for v1.8.1.
- **No `gojira.version` means the newest release** (2026-12-09, Ember; the third
  hand-fiddling item). `ui.latest_gojira_release` reads tenishai/gojira's tags
  (`git ls-remote`, public) and `steps.newest_first` orders them; `gojira_release`
  returns the release the page installs and why (pinned | latest); a render names
  only `cached_gojira_releases()`. The page says what Install Gojira installs and,
  installed, when a newer release is fetched than the one running. Tests:
  `tests/test_gojira_checkout.py` (3 new, fail at c006493) + the example assertion.
- **The stack file stops carrying versions** (2026-12-08, Ember; the fourth hand-fiddling
  item). `App.releases` (+ `source_image` alias) and `App.version`; `App.pinned` /
  `carries_version`; `steps.version_tags` (the dot-or-nothing rule of gojira#187);
  `Installer.image_line` (keep the deploy repo's pin when the file pins none; the old shape
  verbatim; else `resolve_release`); `resolve_release(app, tag)` replaces `ensure_mirrored`
  (`version:` else newest at `releases:`; copy into the install registry; a moved tag stops);
  `_pins` feeds `wait_rolled`; `upgrade(names, to)`; `runs.current_release` (the deploy repo's
  digest against the tags, read in parallel) replaces `set_image`; `perform(..., to=)`; Install
  gets a `CraneCLI`; CLI `--to`; the picker and `upgrade_to` leave the file alone; Check wording;
  `examples/stack.yaml` without versions. Tests: `tests/test_no_versions_in_the_stack_file.py`
  (7) + `tests/test_releases.py` rewritten; the negative run against main is in the PR.
- **No cluster yet** (2026-11-28, Ember). `stack/ui.py` profile_page: when kubectl cannot
  read the cluster (state unknown) and `_derived_in_env` shows `GOJIRA_TERRAFORM=1` with a
  `CLUSTER`, the state is `no-cluster`: the note names the project/region/cluster the install
  makes; `show_card` already covers it (the App card when the App is not usable, else the
  Install Gojira button); `profile.html` gains the block. The route itself never needed the
  cluster (install.sh runs terraform first, then get-credentials). docs/install.md step 4
  says so. Tests: `tests/test_no_cluster_yet.py` (4): the two that assert the new state fail at 0ff7f32; the other two (unknown stays unknown without terraform; the route runs from the new state) pass there and guard what must not change.
  QA (Inkling, black-box on the 9da09d8 archive, brief = the PR's six criteria): 25 probes,
  22 pass, 3 FOUND, all real and fixed in the next commit: `GOJIRA_TERRAFORM="1"` and `1 `
  read raw and left the page unknown (`envfile.plain`: the shell's reading of the plain
  shapes, leading space kept); an env file that is not UTF-8 500'd the page (`ValueError`
  caught beside `OSError`); the App-card variant of the state never said "no cluster yet"
  (the words now precede the card). Probe file: 12/25 fail at 0ff7f32, 25/25 pass on the fix.
- **One press to the end** (2026-11-28, Ember). `model.Setup` (`run`, `restart`) and
  `App.setup` / `App.door` (`<local>:<port>`, `door_ports`); `KubectlClient.exec` (GhCLI-style
  on `KubectlCLI`: `kubectl exec deploy/<app> -- …`, both streams, 600 s, exit code + last
  lines on failure; `FakeKubectl.exec` with `exec_output`/`exec_fail`); `Installer.run_setup`
  (step 10, after cabal's bootstrap: fresh = not all pods ready before the run, or named; skip line
  otherwise; last 8 printed lines shown; restart → `wait_ready`); `steps.Door` +
  `Report.doors` + a note per door at the end of `install`; `Run.doors`; UI
  `POST /p/{name}/open/{app}` (one forward per (profile, app) held by the process, reused
  while alive, `_port_answers` 8 s, 502 with the command otherwise) + a card per door on a
  finished run page + an Open button on the app's row; CLI prints `open <app>: <command>`.
  `examples/stack.yaml` kobo: `setup: {run: python -m kobo_api.bootstrap, restart: true}`,
  `door: 8090:80`. install.md 5–7 → 5 (one press, what you see incl. kobo's bootstrap and
  Open) + 6 (the acceptance). Tests: `tests/test_setup_and_door.py` (10), all fail at 0ff7f32. A forward that exits (port taken) is a 502 even when something else answers on the port.
  QA (Inkling, black-box on the 78c0ae6 archive, brief = the PR's ten criteria): 20 probes,
  17 pass, 3 FOUND — two already fixed in 51dcdbf (not-ready pods still get setup; a dead
  forward is a stop), the third fixed here: a whitespace-only `setup.run` passed `min_length`
  and would have run the container's entrypoint; `door:` now takes any `<digits>:<digits>`.
  Its probe file: 18/20 fail at 0ff7f32, 20/20 pass on the fix.
- **The page asks four things** (2026-11-28, Ember; Shaz's order: start the UI → env →
  roles → Install Gojira → the apps). `stack/site.py` (new): `fill` (the stack file's
  `{org}` `{project}` `{region}` `{cluster}` tokens, named when missing),
  `env_values` (PROJECT/REGION/CLUSTER, `GOJIRA_TERRAFORM=1`, `GOJIRA_GRANTABLE_ROLES` and
  `_CLUSTER_ROLES` as the union of what the apps' contracts ask for — the upstream's
  gojira.yaml read from a clone under --repos else GitHub, the stack file's `contract:` over
  it, the same merge `deploy_repo_files` makes — and `GOJIRA_ENVIRONMENT_CLUSTERS`),
  `write_env` (lossless over an existing file; a new file starts from the checkout's
  `gojira.env.example`). `Stack.load(path, values)`; `Profile.org/gcp_project/region/cluster`
  + `values()`; `Target.values/env_file` → `Options.values/env_file`; `Installer._filled`
  fills a `template:` with the four + `{gojira_token}` + `{app_id}` (env file) +
  `{installation_id}` (`GitHubClient.installation_id`, new on GhCLI + fake). UI:
  `_values_card.html` on both sides of the parse guard, `POST /p/{name}/values` (saves the
  profile, writes the env file, 422 sentences for each refusal), `_derived_in_env` reads the
  file back. CLI: `--set NAME=VALUE` on check/install/upgrade, `--env-file` on install,
  `stack env`. `examples/stack.yaml` + the kobo template carry tokens, no `acme`.
  Tests: `tests/test_site.py` (6), `tests/test_values_card.py` (5), +2 steps, +1 cli; 10 fail
  at ae032c8 (run in a worktree of it with the new files). make check: ruff, mypy 28 files,
  163 pass. LIVE (read-only on GitHub, a scratch env file): the branch's UI on :8098 with
  the real `examples/stack.yaml`, org tenishai / project shaz-learning → the page named the
  four tokens, one press wrote a 94-line env file from the real example carrying the six
  roles kobo's contract asks for, `kobo-room`, `{dev: gojira-sandbox}`, and the strip then
  read `gke_shaz-learning_us-central1_gojira-sandbox`.
- Makefile `check` (ruff → mypy → pytest; mypy added to the dev extra and the gate). `make install` now `uv sync --locked`.
- Slice 1 — install's done is the rolled deployment:
  - `stack/steps.py`: `install_app` ends image apps in `wait_rolled(app, digest)`.
  - `tests/test_install_roll.py`, `tests/fakes.py`: probes, scripts, fakes.
- Slice 2 — the env file as a form (criterion 1):
  - `stack/envfile.py` (new): `parse_lines` / `get` / `get_all` / `validate` /
    `save_env_file` / `example_docs`. Lossless: comments, blanks, unknown keys and
    key order survive a save byte-for-byte; a value with a trailing comment is
    refused the way `scripts/env.sh` refuses it (never written).
  - `stack/clients.py`: `GcloudCLI` (account, projects) + `GcloudClient` protocol;
    `KubectlCLI.list_contexts` (every context the kubeconfig knows).
  - `stack/ui.py`: `GET/POST /p/{name}/env` — the file's values as a form, the
    example's one-line docs, PROJECT picked from `gcloud projects list`, CLUSTER
    from the kubeconfig's contexts. Saves through the lossless writer.
  - `stack/templates/env.html`, `_profile_form.html` (env-file label),
    `profile.html` (env-file link in the strip), `base.html` (knob grid CSS).
  - `tests/test_envfile.py` (13), `tests/test_env_page.py` (9), `tests/fakes.py`
    (`FakeGcloud`, `FakeKubectl.list_contexts`).
- Slice 3 — Check on an empty cluster + Install Gojira (criteria 2, 4):
  - `stack/profiles.py`: `Profile.gojira_repo` (optional; the Gojira checkout
    that owns `scripts/install.sh`).
  - `stack/clients.py`: `KubectlCLI.configmap_value(ns, name, key)` (+ protocol;
    `FakeKubectl` gets it too) — the version straight out of the ConfigMap.
  - `stack/ui.py`: `POST /p/{name}/install-gojira` — runs `scripts/install.sh`
    from the profile's `gojira_repo` with `GOJIRA_ENV` pinned to the profile's env
    file, as a run; refuses when the env file or the checkout's `install.sh` is
    missing, and says so (the env file's values never reach the run's lines);
    on success it checks the pods are ready and reads the version. The profile
    page states an empty cluster ("no Gojira on this cluster yet"), offers the
    button then, and shows the running version when a Gojira is there.
  - `stack/templates/_profile_form.html` (checkout field), `profile.html`
    (the Gojira row: empty-state + button / installed version).
  - `tests/test_install_gojira.py` (12), `tests/fakes.py` (`configmap_value`,
    `namespaces`), `tests/test_preflight.py` (empty-cluster check).
  - **Ember 09 applied** (the three re-provings, each failing at `f6fc666`):
    1. *The version was phantom* — nothing in Gojira ever writes the `gojira-version`
       ConfigMap (no manifests, no script); that read returned "" after a successful
       install. Now read where Gojira actually reports it: `/healthz` ("version")
       primarily, the `gojira-install`/`GOJIRA_VERSION` ConfigMap (what `bootstrap.sh`
       writes, `bootstrap.sh:148-150`) as fallback, "running, version unknown" as last
       resort. (The `/healthz` read was *claimed* in this round but not wired — the
       code passed no client; Ember 10 item 3 caught that, and the wiring is in the
       10 block below. As of the 10 round the claim is true.)
    2. *The installed state kept the button* — it now says "Gojira v1.3.1 is on this
       cluster" and the button relabels **Run install.sh again**: *make install* from a
       newer checkout is how Gojira is upgraded, so the surface for it stays.
    3. *The check wording + a third state* — a missing namespace is a *warn*
       ("no Gojira on this cluster yet") with every app row still running ("not
       installed yet — Install Gojira first"), distinct from a dead kubectl (still a
       *fail*). The page gains a fourth state, *unknown* (unreadable cluster: no
       state, no button). The `namespaces()` list (None = unreadable) is what tells
       the empty case from the dead one.

## The mark + saw_running rule (final, note 03)

`wait_rolled` always marks the latest run's `(status, conclusion)` when the
watch begins, plus a `saw_running` flag (it saw the run in flight under the
watch). The stop: the run completed without success AND (the tuple differs
from the mark OR `saw_running`). Waiting states (`queued`, `in_progress`)
never stop. The `mark: bool` parameter is gone.

This restores the old `wait_rolled`'s fast-fail (stack#13) without the
mark-only defect: an in-flight→failure transition whose tuple equals the mark
(upgrade, probe E) stops; a healthy `queued → in_progress` (install, probe A)
and an earlier run of the same shape (install, probe B) do not.

**Both call sites** (install, upgrade) call `wait_rolled` bare.

## Ember's pass (handoff/02)
- Probe A (queued at mark → in progress → flip): false stop, fixed.
- Probe B (earlier run at mark, merge's run queued): false stop, fixed.
- `_pinned_digest` returns `""`.

## Ember's pass (handoff/03)
- **The mark alone can't catch upgrade failure.** The upgrade's mark IS a
  failure tuple (the pin's contract check, finding #20); the merge's run
  going in-flight then failing is the *same* tuple — `saw_running` is the
  discriminator. `wait_rolled` gained the flag (restoring the old
  `saw_running` fast-fail); probe E covers it. Fails on the mark-only
  commit, passes now.
- Old code left an implicit `saw_running` (it caught failure on
  in-progress→complete); the new code makes it explicit.

## Ember's pass (handoff/04): slice 1 ACCEPTED at edd4e21
- Ember ran `make check` (87, green), CI green, and a negative check of the
  probe against bdab038 (fails, old behaviour) plus a second `_upgrade`
  probe (stops in 0.06 s). Slice 1 accepted.
- **One finish, folded into slice 2**: probe E called `inst.wait_rolled(...)`
  directly, so a later move or re-mark of the call inside `upgrade_app` would
  keep it green while the regression came back. It now goes through
  `_upgrade` (the real path: `upgrade_app → settle_setup_pr → wait_rolled`),
  with Ember's timing assertion (stop well inside a 3 s window). Verified:
  passes at edd4e21, fails at bdab038.

## Slice 2 notes
- **Lossless, not canonical.** The writer rewrites each key the file already
  carries in place (old value when the form didn't name it — unknown keys survive)
  and appends only keys the form introduced. It never re-orders, re-writes comments,
  or blanks the file to the example's shape. The round-trip of an untouched file is
  byte-identical.
- **Docs are the example's.** `example_docs` reads the profile's Gojira checkout's
  `gojira.env.example` (the source of truth, which moves with Gojira's releases); the
  page's own one-liners in `KNOWN_KNOBS` are the fallback when no example is found.
  A key's doc is the last comment line of the block directly above it (Gojira wraps
  long comments); an all-dashes section banner is a divider, not a doc.
- **Honesty (constraint 04).** The page says Gojira loads the file when it
  provisions, and that saving rewrites values in place and leaves the rest exactly
  as written. It does not claim `check`/`install` consume the file — the install
  engine doesn't read `profile.env_file` yet (that is slice 3, Install Gojira).
- **The one bug that cost the slice.** `FakeGcloud` stored its project list in
  `self.projects`, shadowing the `projects()` method, so the route's
  `gcloud(...).projects()` raised `TypeError: 'list' object is not callable`, which
  the route's `except` swallowed into an empty pick. Renamed the attr to
  `_projects`. The page now lists projects and contexts.
- **Jinja note.** The page's pick-list is a `<datalist>` per knob (PROJECT, CLUSTER),
  the native way to offer picks without changing the input's value semantics.

## Ember's pass (handoff/06): slice 2 reworked, pushed
- **Process**: the two commits were local-only; now pushed to `origin/main`.
- **Item 1 (CLUSTER pick never lists on a real machine)**: the route called
  `kubectl(profile.target().env)` positionally, and `KubectlCLI.__init__
  (context="", env=None)` took the dict as `context`; the broad `except
  Exception` swallowed the resulting TypeError into an empty pick. Both
  clients are now called **keyword-only** (`kubectl(env=…)`, `gcloud(env=…)`),
  the `except`s narrowed to `ToolError`, and the test factories are
  `lambda *, env: …` so a positional call fails instead of quietly emptying
  the pick. `make check` + a browser check show the picks on a real machine.
- **Defect 2 (clear-a-knob)**: `save_env_file` now writes every knob the form
  passes through — an emptied field the file carries becomes `KEY=` (env.sh
  reads it unset), a key not in the file and empty is not appended. Test:
  set, clear, `KEY=`.
- **Defect 3 (indented comment)**: the writer treated any `#…` line as a
  comment; env.sh skips only `''|'#'*` (a column-0 `#`), so an indented one
  is a refusal at provision. `validate` now mirrors that exactly (verified
  against the real env.sh: `KEY=1 # why` and an indented `#` refuse; a bare
  `K=1#x` does not — a `#` on a non-space char is still the value). I was
  wrong that a "mid-line `#" is valid: that clause is the env.sh error itself.
- **Item 4 (transcribed copy)**: the load test now sources the **real**
  `scripts/env.sh` (skips on CI where the checkout is absent). My local
  `~/src/git/gojira` is 8 commits behind origin; the rule tested is the one
  at HEAD.
- **Item 5 (`_example_path` guess)**: it no longer guesses
  `~/src/git/gojira`; it resolves under the profile's repos dir only (the
  stack's gojira repo, else the first clone), and an absent dir is a note,
  not a crash. The prefer-test uses a marker the fallback can't contain.
- **Item 6 (truncated docs)**: `example_docs` returns the **whole** comment
  block directly above a key, in reading order (a wrapped comment is its
  sentence, not its last line); a `---` banner is a divider, not a doc;
  multi-line docs render via `white-space:pre-line` (CSS clamps, no
  truncation in Python). The page shows the full CLUSTER/GOJIRA_TERRAFORM/
  GOJIRA_OBSERVE_JOB_IMAGE paragraphs.
- **Item 7 (account shadowing)**: `FakeGcloud` stored its account in
  `self.account`, shadowing the `account()` method; the `self._account` fix
  is in. The env page now shows the gcloud account next to the projects list.
- **Item 8 (trailing-blank bloat)**: `_render` drops the artifact blank an
  end-of-file newline splits into, so an append lands under the content, not
  a spurious blank. (No byte-count needed — the round-trip is byte-identical
  and that is the guard.)
- **Item 9**: the section below.

## Ember's pass (handoff/07): slice 2 ACCEPTED at 6792b1f; three carry-overs
- **Acceptance.** `make check` 112, CI success; the negative check (HEAD's tests on a
  worktree at 9a1490a) → 5 fail / 15 pass / 5 skip. Probes rerun live (8 contexts,
  `GOJIRA_CI_RUNNER=` cleared, the indented-comment refusal, the real env.sh, the
  example round-tripping byte-identical). And my "8 behind" caveat was wrong:
  `~/src/git/gojira` is at origin/main, `git diff HEAD origin/main -- scripts/env.sh`
  is empty. **Slice 2 is accepted.**
- **Carry-over 1 — item 6 was half done.** My `top`-grouping matched a key only to the
  keys sharing *its* comment block; a key with an *empty* block (the second of a
  documented pair) got `top = its own line` and matched nothing, so PEM, EMAILS and
  OBSERVE_CLUSTERS still showed the fallback one-liner. Rule now: a key with no doc of
  its own inherits the key immediately above it (REGION, under PROJECT, which is
  banner-only, correctly stays `""`→fallback). Tests: the pair's shared paragraph
  reaches the second key, against the real example and a synthetic; both fail at
  6792b1f.
- **Carry-over 2 — item 8 was not fixed.** `_render` dropped the split's trailing blank,
  but `save_env_file` appended *before* `_render`, so the new line landed after the
  blank and it was no longer last: `PROJECT=acme\n\nREGION=us\n`. The append is now done
  inside `_render`, after the drop, so it lands under the content; a no-append
  round-trip is still byte-identical. Test: that exact input/output; fails at 6792b1f.
- **Carry-over 3 — the phantom "no kubeconfig pinned" note.** `ctx_note` was set to the
  default before the `if` and replaced only on error, never cleared on success, so the
  page listed contexts *and* said no kubeconfig was pinned. It is now set only in the
  two branches that mean it. Test: a profile with a kubeconfig and contexts shows no
  note; fails at 6792b1f.

## What I pressed (handoff 07, the profiles rewrite)
Ember found `~/.config/stack/profiles.yaml` rewritten at 00:13, with the `prod`
profile gone and only `test` left; he restored `prod` from his transcript. I pressed
nothing at a profile-save form. What actually happened: I started the app with
`serve(profiles_path(), 8731)` — the **real** profiles path, not a scratch file — to
look at the env page, then created a scratch `prod` profile by **writing directly to
the shared file** (a `Profiles.put`/`save` in a Python one-liner), and deleted it when
done. The deletion is what Ember caught mid-flight. I had also claimed `Profiles.save`
"drops any field the loader does not round-trip (the restored prod lost its cloud
account)" — that was wrong (Ember 08): `Profile` declares `cloud_account`
(profiles.py), the form posts it (ui.py), and the restored file carries it
(`grep cloud_account ~/.config/stack/profiles.yaml` → 1). What I read at 00:13 was
my own one-profile file, before the restore at 00:19; there is no field-drop bug.
A claim without a reproduction is exactly what this file keeps out, so the sentence
is gone. The `--profiles` flag a scratch check should use already exists
(`stack ui --profiles <tmp>`); it was simply not used. Rule going forward, as Ember
set it: **a browser check runs against a scratch profiles file, never the operator's.**

## Slice 3 notes
- **Honesty about the engine.** Install Gojira runs the checkout's own
  `scripts/install.sh` (the proven path, `GOJIRA_ENV` pinned via `tool_env`), not the
  stack-installer engine — the env file is the contract, and the values never reach
  the run's lines (only the script's stdout does). The button's caption says so.
  The stack engine (Install/Upgrade, the per-app rows) stays separate: an empty
  cluster is stated on the page, not consumed by the engine's app rows.
- **Done, as Ember set it.** The run is done when the script exits 0 *and* the
  pods are ready; the version is read from the ConfigMap (criterion 4), which is
  why `configmap_value` exists.
- **`wait_rolled` reused** for the pod readiness after install.sh; `pods_ready`
  reports `(ready, total)`.

## Test count
134 passed, ruff clean, mypy clean (mypy is in the gate now).

## Ember's pass (handoff/11): the 10 round, re-proven (5e4e998)
- **Verdict.** The 09 items are all in on code and fakes. (Ember 12 corrected the
  earlier draft of this paragraph: `install-gojira` ran to `done` **in the test** —
  with the real `_gojira_version` and the real `open_gojira` against the fakes — not
  on a real cluster; Ember found no Cloud Build and no rolled Deployment on either
  cluster it can read, so it counted the fake-backed proof and not a live one. The
  first live press of the button is what note 13 set up: the throwaway `qa` cluster.)
  Two live defects 5e4e998 still carried.
- **Item 0 — `namespaces()` returned bytes** (`stack/clients.py`, `KubectlCLI.namespaces`):
  `subprocess.run` without `text=True` → `r.stdout` is bytes, so
  `stack.gojira.namespace not in listed` was *always* true — a running cluster
  reported as empty (and `test_tools_are_asked_for_only_when_the_stack_needs_them`
  only asserted the list *contained* the namespace, never its type). Now `text=True`.
  Tests: a unit test that `namespaces()` returns `list[str]` (a kubectl on PATH
  listing three), and a `preflight` on a cluster that lists the gojira namespace →
  the warn row is absent, `open_gojira` is reached. (The `env=` kwarg is not optional:
  the `KubectlClient` Protocol and `FakeKubectl` both require it, so the test passes
  one; a no-arg `KubectlCLI()` was a reviewer-idealisation, not the real surface.)
- **Item 1 — `say=run.add` was an unwired crash** (`stack/ui.py`, the
  `install_gojira` `work`):
  `open_gojira(..., say=run.add)` — `Run.add` wants two args; `say` is a
  one-arg logger, so it crashed to a `TypeError` (not a `ToolError`) the moment
  `open_gojira` fired. It never surfaced because test A pins *precedence*, not
  *wiring* (it replaces `_gojira_version` wholesale and hands a ready `FakeGojira`,
  so `open_gojira` is never called — a run with the real `open_gojira` and no
  working `kubectl`/`gcloud` dies at `pods_ready` first, which is why the whole
  test suite passed while the real thing failed). Now `say=run.say`. Test (new,
  real-wiring): the install endpoint with the real `_gojira_version` and the real
  `open_gojira` (classes patched, `KubectlCLI`→`FakeKubectl`, `HttpGojira`→
  `FakeGojira`) → the run is `done`, not `failed`.
- **Item 2 — the type gate.** Mypy added to the dev extra and to `make check`
  (`ruff → mypy → pytest`); first run surfaced 37 pre-existing errors (a `say: object`,
  a dict of `str` holding lists, a `Protocol` stub with a method the `Http` impl
  lacks, an `Optional` profile dereferenced, an `UploadFile` `.strip()`, the
  `logs_grep` ABC missing `since`, the `_NoGojira` stub not conforming to the
  `GojiraClient` Protocol, the `envfile`/`model` narrowing, the test method-assigns).
  All fixed → clean on `stack/` and `tests/`.
- **Nits fixed.** `test_an_empty_fake_cluster_warns_not_refuses` now says it is the
  rename proof (and notes it passes at 811e21f with HEAD's fakes.py — copy the test
  but keep the parent's fakes.py to see the `TypeError`).

## Ember's pass (handoff/10): the 09 round, re-proven (811e21f)
- **Verdict.** The two criteria that failed at f6fc666 now hold, checked the way 09
  asked (real `preflight()` on a reachable fake with no namespace; real prod page
  read-only showing `Gojira v1.3.1` + `Run install.sh again`). Three fixes remain.
- **Item 1 — the app-row wording.** `check_cluster` had `not installed yet — Install
  Gojira first` for *every* app without a row, whatever cluster — wrong in the common
  case (a Gojira is there, this app is not on it: Install *the app*). Now it keeps
  the old words (`not connected; Install does it`); the empty-cluster branch of
  `preflight` supplies the `Install Gojira first` wording via a new `not_installed`
  parameter on `check_cluster`. Test: `check_cluster(stack, kc_with_ns,
  FakeGojira(apps=[]))` → `not connected`, not `Install Gojira`.
- **Item 2 — `FakeKubectl.namespaces()` was uncalledable.** The instance attribute
  `self.namespaces: set` shadowed the `def namespaces()` method (`TypeError: 'set'
  object is not callable`); nothing called it, so nothing caught it (same class as
  `FakeGcloud.account` in note 06). Renamed the set to `ns_set`. Test: a `preflight`
  with `KubectlCLI` patched to a namespace-less `FakeKubectl` → the warn row.
- **Item 3 — STATUS said `/healthz`; the code never read it.** The 09 round claimed
  `/healthz` was primary but passed no client (so it never was). Now wired in the
  *install run*: after `pods_ready`, it `open_gojira` (the port-forwarded client) and
  passes it to `_gojira_version`, so the run's version is `/healthz`-primary with the
  `gojira-install` ConfigMap as fallback. The *page* still reads the ConfigMap only —
  `GOJIRA_VERSION` in that map is the very value `/healthz` serves, and the page
  avoids a port-forward per load. Test: ConfigMap absent, the fake's `health()`
  carries the version → the run reports it. New `FakeGojira.close()`.
- **Nits fixed.** The duplicated second half of the empty-cluster preflight test
  deleted; the no-op `except ToolError: raise` and the unused `out` from
  `_run_install` removed (it now returns just the exit code); the namespace-only note
  says `pods not all ready (1/2)` (true in both a half-failed install and a rollout
  where one pod still answers), not `nothing answers`.

## Ember's pass (handoff/09): slice 3 — the version, the button, the states
- **Verdict.** The direction (a *button that runs the install*, not a page that
  pretends the engine consumed the env file) stands. Three things must be re-proven.
- **Item 1 — the check wording.** A missing namespace is a *warn* ("no Gojira on
  this cluster yet"), not a fail, and every app row still runs ("not installed yet
  — Install Gojira first"); a dead kubectl is still a *fail*. Implemented in
  `preflight` via `KubectlCLI.namespaces()` (a reachable list = the cluster answered;
  None = it did not), so the empty case and the dead case are distinct.
- **Item 2 — the version was phantom.** Nothing in Gojira writes the `gojira-version`
  ConfigMap; that read returned "" after a successful install. Now: `/healthz`
  ("version") → `gojira-install`/`GOJIRA_VERSION` (what bootstrap.sh writes) →
  "running, version unknown". New `GojiraClient.health()`.
- **Item 3 — the third state.** The page gains *unknown*: an unreadable cluster shows
  "Could not read this cluster" and offers no button and no empty claim.
- **Item 4 — the installed state keeps the button.** "Gojira v1.3.1 is on this
  cluster" + **Run install.sh again** (a newer checkout's install.sh is how Gojira is
  upgraded). And *namespace-only* (a half-failed install leaves exactly this, as does
  any pre-v1.0.0 install): "namespace gojira exists, nothing answers" + the button,
  no version. The four states: empty → button; namespace-only → button; installed →
  version + re-run; unknown → no claim, no button.

## What handoff/01 still has (Ember 12's slice map)
Criterion 1 (the env-file form, slice 2) is accepted in note 07. Slice 3
(criteria 2, 4) is accepted in note 12. What is left:
- **Slice 4 — the GitHub App pause card (criterion 3):** the profile page shows the
  card instead of the Gojira row + Install Gojira button when the env file has no
  usable App id/pem; Done runs three checks (pem parses, JWT → GET /app answers for
  that id, the installation covers the stack's repos) and writes the id + path into
  the env file. Now pressable live on the throwaway `qa` cluster (note 13): a second
  profile `qa-noapp` on the same kubeconfig with the two App lines removed renders
  the card; Done runs the three sentences against the real App once filled in.
- **Slice 6 — criterion 7, a run survives the operator** (`stack/runs.py` `Runner(store)`,
  `Runner._keep` / `_load`, `Run.sink`, `RESTART_LINE`; `stack/ui.py` gives `make_app` the store
  `<profiles dir>/runs/`): every run is a `<id>.jsonl` (header, a record per line, the end),
  mode 600, written as it goes; a new `stack ui` lists them all with their lines and how they
  ended, numbers the next run after them, and shows a run the process died under as failed
  with one line saying so (a half-written last record is dropped). The second press is the
  engine's own idempotence. Test: two kept runs + one unfinished file through a restarted
  Runner and the page.
- **Slice 5 — criterion 5, a missing file is a pause card, not a stop** (`stack/steps.py`
  `Installer._present` / `Options.on_pause`, `on_resume`, `file_wait_seconds`; `stack/runs.py`
  `Pause`, `Run.paused`, `Run.status == "paused"`, `perform(on_pause=, on_resume=)`;
  `stack/ui.py` `POST /runs/{id}/resume`; `_lines.html` pause card; `check_files` warns): a
  `file:`/`template:` source whose file is absent says which file and for what, pauses, and
  looks again every poll or at once on Done; the file's bytes are read only after it is there
  and reach nothing but the Secret. The CLI polls the same way with no card. Tests: the engine
  continues when the file appears (and the bytes never reach a line), stops naming the path
  after `file_wait_seconds`, the page shows the card and Done resumes it, Check warns.
- **The stranger's stack file** (`examples/stack.yaml`, `examples/stack/`, `docs/install.md`):
  every app from a published image on ghcr (litellm-deploy, cabal, kobo; liminal joins when it
  has an image), deploy repos in the stranger's own org, one file brought by hand (the App's
  key). `docs/install.md` walks from an empty project through Gojira to the room. The installer
  reads an upstream's `k8s/base`, `gojira.yaml` and cluster objects from GitHub when nothing is
  cloned under `--repos` (`GitHubClient.list_dir`, `Installer.deploy_repo_files` /
  `apply_cluster_objects`); `check_files` says so instead of failing. README's Quickstart runs
  this file; the dogfood file is named as ours.
- **States, not failures — a merge the repo's rules refuse** (`stack/steps.py`
  `Installer.try_merge` / `settle_setup_pr`, `stack/clients.py` `merge_refused`): when the
  installer merges a setup PR itself and GitHub's rules want a review, the run says so with
  the link ("approve it and the install continues"), waits, and tries the merge again on
  every poll, so the person only approves. gh failing to reach GitHub is still a stop. A
  provision that fails twice now names the app's page on Gojira (`Installer.app_page`),
  not "the app's page" with no address. Found live 2026-11-27: the first Install on a public
  deploy repo stopped at exactly this (tenishai/litellm-deploy#13); the Gojira half is
  tenishai/gojira#160 (a refused merge waits in `awaiting_pr` instead of `failed`).
- **Slice 4, Ember's review fix** (this commit): `GhCLI.installation_covers(app_id, pem_path, repos)`
  takes the credential explicitly and signs with the key behind the path — at 19c63a8 the
  handler poked a private attribute holding the *path* and the method signed with that
  string, so a Done on a real App raised `InvalidKeyError` (a 500) after (a)+(b) passed;
  the fake could not show it. Also: the token mint's status is checked, and an "all repos"
  installation covers only its own account's repos. `tests/test_app_card.py` drives the
  real `GhCLI` against a stub GitHub that verifies each App JWT with the pem's public key.
- **Slice 4 — criterion 3, the GitHub App pause card, done** (`19c63a8`): the profile
  page shows the card **instead of** the Gojira row + Install Gojira button when the
  env file has no usable App id + pem — no id, no pem, a pem path that does not
  exist, or a key that does not parse as RSA (`stack/ui.py::_app_usable`, four local
  checks; the key is read only to test it, never echoed). Installed cluster → no
  card (the gate is passed); unreadable cluster (unknown) → nothing, card or
  button. The card's **settings table is read from the checkout's
  `docs/github-app-setup.md` at render time** (`stack/ui.py::_app_setup_doc`) — never
  a copy in our tree (the note: the table changed twice this month); a missing doc
  or checkout gets one sentence naming the profile field, as the refusals do.
  **Done** (POST `/p/{name}/app-card`, `stack/ui.py::app_card_done`) runs the three
  checks in order, naming the first failure: (a)+(b) `GhCLI.app_identity(app_id,
  pem_path)` (pem parses + a JWT signed with it answers `GET /app` for that id) and
  (c) `GhCLI.installation_covers(repos)` (the installation reaches every repo the
  stack names, or is installed on all). On a full pass it stores **only the id and
  the pem path** in the env file through `envfile.save_env_file` (lossless for the
  rest) and returns with the card gone. The pem's bytes never appear in a page or
  run line (`tests/test_app_card.py::test_pem_body_never_on_the_page` greps a known
  body). 8 new tests, 7 failing at `d603c9f`; 142 pass. `FakeGitHub` grows
  `app_identity`/`installation_covers`. **Receipts (live, read-only):** a scratch
  profile at the real `~/src/git/gojira` checkout with the two App lines removed
  renders the card with the doc's current six-row permission table and the doc
  link; a working App in the env file renders the installed state, no card.
- **Slice 5 — criterion 5** (a missing file is a pause card, not a stop), **slice 6 —
  criterion 7**, then **criterion 10 (the stranger run)** closes handoff/01.
- Criteria 8 and 9 are checked at every slice.

## Next
- The GitHub App from a manifest (two clicks: Create on GitHub, Install) in place of the
  card's typed id and pem path; `installation_id` already reads the installation.
- Drop `cbl`: cabal's login and mint over its HTTP API.
- A bootstrap command that fetches stack and Gojira and checks the tools, so step 1 is one line.
- Slice 5 (the missing-file pause card): the env file that does not exist yet is a
  pause card on the profile page — the page names the exact path it needs, links the
  `gojira.env.example` the profile's Gojira checkout ships (when one is under its
  repos dir), gives the one-line copy command, and offers a **I have the file now**
  button that re-reads the path and re-validates with `envfile.validate` (it does
  not save the file). A missing file is a pause the operator clears, never a
  dead-end refusal. Then slice 6 (criterion 7: a *wrong* file is a pause too, same
  card shape, one-line fix, same re-read button), then criterion 10 (the stranger
  run) closes the increment. Same rules as slice 4: tests that fail at the parent
  commit, `make check` green, STATUS names the slice with file:symbol, receipts or
  a fake-backed sentence. Criteria 8 and 9 at every slice.
