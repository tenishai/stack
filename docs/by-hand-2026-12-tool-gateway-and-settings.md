# What was done by hand: an install moves to agentgateway and stops needing a settings repository

A design record for the installer: what two running installs (one production, one dev) needed done by hand between 2026-12-25 and 2026-12-29, written down so the installer can take the steps over. Nothing here changes the installer's code. Versions: kobo 0.3.137 to 0.3.139, bab 0.4.56, runtime v0.19.1, Gojira v1.10.6, agentgateway v1.8.1.

Each item says what a person did by hand and what the installer could do instead.

## 1. The tool gateway (agentgateway) is not something the installer knows

By hand:

- Copied the controller and proxy images into the install's registry, by digest.
- `helm upgrade --install` for the CRD chart and the controller chart, with a values file that points at the copied images.
- `kubectl apply -k` of three files: two namespaces, the Gateway (its Service a ClusterIP), and a Role that lets the room write in its own gateway namespace only.

Ask: agentgateway as a piece the installer can install and upgrade, the same way it does the other apps. Today it is a folder of files and a README.

## 2. The permission service needs two settings for the gateway

By hand: added `BAB_PROXY_TOKEN_AUDIENCE=agentgateway` and `BAB_TOOLS=<the tool sets to serve>` to the deploy contract, then pressed Run setup again in Gojira.

Ask: the installer's bab template carries both when the gateway is installed. An Install press on bab with the old template would write the contract without them and agents would lose their tools.

## 3. The room is told about the gateway by four settings, and reads settings only at start

By hand: set `agentgateway_url`, `agentgateway_namespace`, `agentgateway_gateway`, `agentgateway_listener`, then `kubectl rollout restart` of the room and its worker. The room then moved every agent in two passes without help.

Later, by hand again: took the first gateway's four settings out in two steps (its address first, then its admin address, config repository and namespace), with a room restart after each. After the first step the room rewrote each agent's files once and each agent restarted once. After the second nothing restarted.

Ask: nothing new in the installer; the next item removes the restart-by-hand.

## 4. The room's settings were moved out of the settings repository, by hand, into its config Secret

kobo 0.3.139 runs with no settings repository when its own file names the skills and personas storage. To get there on an existing install:

- A script read the config Secret, laid every setting of the repository's `org.yaml` into it, took `org_repo` out, saved the old Secret beside it, wrote the new one and restarted the room.
- Before writing, the same merge was checked inside the room's pod with the room's own code: the settings from the one merged file had to equal the settings the room had that day, all of them, or the script stopped.

Asks:

- The installer's room template no longer names `org_repo`, and its check no longer looks for that repository. Every setting lives in the template.
- The installer's template is stale in three more places: it names the first gateway (`liminal_url`), it pins runtime v0.10.0, and it sets no model gateway.
- A way to write the room's config again from the template on an install that already runs. Today an upgrade only moves image pins, so a setting change is a hand edit of a Secret. We wrote a second script for that (template in, the two secret values kept from the live Secret, room restarted). It belongs in the installer.

## 5. The runtime every agent runs on

By hand: copied the runtime image into the install's registry by tag and digest, changed the pin in the settings file, restarted the room, pressed Update every agent. On an install that builds agent images this was one build per agent, about ten minutes for thirteen agents.

From kobo 0.3.139 the pin is set on Admin, Services, Change runtime and kept in the room's database, so only the image copy is left by hand.

Ask: a release picker for the runtime that copies the image, as the app pages already do for apps.

## 6. Gojira was upgraded by hand

By hand: copied the image, patched the `gojira-install` ConfigMap's version and the Deployment's image. Gojira's Clusters page has a card that does this; it was not used, so Gojira holds no record of who upgraded it or when.

Ask: none. Use the card.

## 7. The model gateway is a folder of files

By hand, earlier and unchanged here: a namespace, a service account, a config and a Deployment applied with `kubectl apply -k`, plus a database and a Secret made once.

Ask: the model gateway as a piece the installer knows.

## 8. A stored credential had to be typed again

One vendor connection's credential was stored in the first gateway's form. The move needed it entered again. kobo 0.3.138 added Replace on every connection that takes something typed, so this is a page action, with no grant lost.

Ask: none.

## 9. Agents that run their own code

Two agents on this install run their own code instead of the runtime. One of them cloned repositories with a token from the first gateway. Its code had to change to ask the new gateway (an MCP session, the agent's own token from a mounted file, tool `github-clone_clone_token`).

Two things went wrong that a note in the docs would have prevented:

- The new gateway names repositories in full (`<org>/<repo>`); the first gateway gave bare names. The agent's start-up check compared the two and stopped.
- The room had already closed that agent's clone tool on the first gateway when the tools moved, so going back to the old code could not start a pod either. The running pod had only kept going on clones already on disk.

Ask: the guide for connected agents says both, and the room's page for such an agent says when its old route has been closed.

## 10. The switchboard's config still named the first gateway

The switchboard's identity file had a block for the first gateway and one stock persona with that gateway's tools. Taking both out is a ConfigMap write and a switchboard restart, by hand.

Ask: the installer's switchboard template drops both.

## What an install no longer needs after this

- A settings repository for the room.
- The first tool gateway app, its config repository and its namespace, once its log has been quiet for two days.
