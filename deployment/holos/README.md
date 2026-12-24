# Onyx on a Holos cluster

This directory runs a preview of each pull request to Onyx on a Holos cluster. The
Holos images workflow (`.github/workflows/holos-images.yml`) builds the images from
the `holos` branch, and the Holos PR images workflow builds those of a pull
request ([Images of a pull request](#images-of-a-pull-request)).

| File | What it is |
| --- | --- |
| `../../.holos/preview.yaml` | The recipe: what a preview runs, in terms of a cluster's capabilities ([The recipe](#the-recipe)). |
| `app/` | The image `onyx-app`: the containers `api` and `mcp` of a preview. |
| `nginx/` | The image `onyx-nginx`: the container `app` of a preview. |
| `model-server/` | The image `onyx-model-server`: the model server of a preview and of the shared data's workers. |
| `schema_version.py` | Prints the version of the database schema, which the image workflows put in a label of `onyx-app`. |

## The recipe

`.holos/preview.yaml` says what a preview of a pull request runs, in terms of
the capabilities that a Holos cluster offers. The contract of
the file is in
[the distro's page for app teams](https://github.com/holos-run/distro/blob/main/docs/pull-request-previews.md).

| Part of the recipe | What it is |
| --- | --- |
| `shared`: `db`, `cache`, `files`, `search` | A PostgreSQL database, a Valkey, a bucket and an OpenSearch. The platform runs them and makes their logins. |
| `shared.workloads`: `workers` | `background` and `indexing`. It takes the admin logins for the setup, and then the writers' logins. |
| `modelAccess`: `model` | The platform's model gateway, for `workers` and `app` |
| `workloads`: `app` | `app` (nginx), `api`, `mcp`, `web` and `model`, with the writers' logins |

**Previews share data by schema.** The label `run.holos.capabilities.schema` of
`onyx-app` names the version of the schema: the revision of the newest migration
and a digest of all migrations. Previews with the same version, and with the same
`shared` part in their recipe, share one set of data. Its `background` runs the
`onyx-backend` image of a commit of `holos`. So a pull request that changes the
workers' code and no migration does not show that change. To try it, set
`shared.pullRequest` to the number of the pull request, which gives it data of its
own.

**Good to know:**

- The platform makes the writer of PostgreSQL and the writer of OpenSearch. The
  setup only grants PostgreSQL's writer its rights. OpenSearch serves its security
  API to nobody, so `HOLOS_MEMBER_OPENSEARCH_MANAGED=true` turns that step of the
  setup off.
- `HOLOS_LAYER_LLM_API_BASE` and `HOLOS_LAYER_LLM_API_KEY` are the address of the
  model gateway and a placeholder key. The setup puts them in the LLM provider,
  which then offers `HOLOS_LAYER_LLM_MODEL` alone. The project must be allowed to
  use that model on the cluster.
- The setup indexes `https://holos.run/docs/distro/`, about 30 pages, and not all
  the docs. The workers index about 4 pages in a minute, so all 277 pages take
  more than an hour, and a pull request with a migration waits for the index.
- `mcp` takes no login: it asks the api for everything.
- `api` does not wait for the writer's rights. A preview starts when the shared
  data is ready, and by then it has them.

**Check it** with read access to `holos-run/capabilities`. The workflow Holos
recipe (`.github/workflows/holos-recipe.yml`) does the same for a pull request
that changes the file:

```bash
GOPRIVATE=github.com/holos-run go run github.com/holos-run/capabilities/cmd/preview-recipe@main .holos/preview.yaml
```

The workflow reads that repository with the deploy key in the secret
`CAPABILITIES_DEPLOY_KEY`, at the commit that the workflow names.

## The setup of the shared data

A layer is one set of shared data: the databases, the bucket, the search index and the
workers that several previews use. In the code the word is `layer`, as in
`HOLOS_LAYER_*`. The container `background` of the workers runs
`backend/scripts/holos_layer_background.sh`: `alembic upgrade head`, then
`python -m onyx.holos_layer_setup`, then Onyx's supervisord with the Celery workers,
beat and `holos_layer_watch`.

`python -m onyx.holos_layer_setup` runs at each start of the background, before
supervisord. Nothing else can do these steps: only the background reaches the
layer's PostgreSQL, and only previews run an api. Each step is idempotent. The
variables are in the recipe. A step is off when its variables are
unset.

1. `setup_onyx` for the default schema, and the file store's bucket.
2. With `HOLOS_LAYER_LLM_PROVIDER` (`anthropic`) and `HOLOS_LAYER_LLM_MODEL`
   (`claude-haiku-5-5`): one LLM provider named `Anthropic`, as the admin page
   makes it, with the API key `placeholder`. No real key is stored. The model is visible and is the
   default chat model. A provider that exists keeps its key; only the default
   is set again. The log says "The layer's LLM provider is set: anthropic
   claude-haiku-5-5." With `HOLOS_LAYER_LLM_API_BASE`, the provider is at that
   address with the key `HOLOS_LAYER_LLM_API_KEY`, also one that exists, and a new
   one offers only the model.
3. With `HOLOS_LAYER_DOCS_URL` (`https://holos.run/docs/`): one web connector
   named `holos.run docs`, a recursive scrape of the URL, public, with its
   credential and pair. The layer has no users yet, so they have no owner, as
   Onyx's own default pair has none. One of that name that exists is left as it
   is. The beat starts its first index. The log says "The layer's web connector
   is set: https://holos.run/docs/."
4. With the `HOLOS_MEMBER_*` variables: the members' scoped
   credentials ([What a preview can do with the shared data](#what-a-preview-can-do-with-the-shared-data)). It makes the
   member role, as the owner, grants it DML on the `public` schema and sets the
   default privileges for tables the owner makes later, then makes the
   OpenSearch user as `admin` through its admin API. The log says "The layer's
   members' credentials are scoped." Then it connects as `onyx_member` and
   creates a user, as a sign-up does, and always rolls it back. The log says
   "The layer's members can create a user: onyx_member." If the member cannot,
   the error says "A member of the layer (onyx_member) cannot create a user"
   and gives the database's reason. If previews keep `user` busy, the check is
   skipped with a warning ([What a preview can do with the shared data](#what-a-preview-can-do-with-the-shared-data)). A
   failure stops the setup, so the log never says it is done. Without the keys
   the step does nothing; with only some of them it fails. With
   `HOLOS_MEMBER_OPENSEARCH_MANAGED=true` it makes no OpenSearch user.
5. Last, the log says "The persistence layer's setup is done."

The owner's credentials end with the setup. Before supervisord starts the
Celery workers and beat, the background's command puts the members' scoped
credentials in place of the owner's, and logs "The layer's background runs with
the members' credentials." The workers take tasks from the layer's Valkey,
which every preview can write to, so a preview can enqueue any task with any
arguments. With the members' credentials, no task can do more than the preview
itself could. The registered tasks that delete or create storage, and what they
do on a layer:

| Task | What it would do | On a layer |
| --- | --- | --- |
| `run_old_index_reclaim_task`, `check_for_old_index_reclaim` | Drop an old index, named by a `search_settings` row | Members cannot write `search_settings`; the reclaim refuses a name that is not `danswer_chunk_[a-z0-9_]+`; `onyx_member` cannot delete an index; OpenSearch refuses a wildcard delete (`action.destructive_requires_name`). |
| `run_port_attempt_task`, `warm_index_before_swap_task`, `check_for_port` | Copy documents into a new index after a change of the search settings | No new search settings can be made, and `onyx_member` cannot create an index. |
| Connector deletion, pruning, `process_single_user_file_delete`, `cleanup_*` | Delete documents and their chunks, and user files' objects | Data in `danswer_chunk*` and the layer's bucket, which any preview may delete itself. |
| `monitor_opensearch_resources` | Read every index's stats | `_cat/indices` is refused to `onyx_member`; the task logs the error. |

No registered task takes a table, bucket or index name as an argument; tasks
that run DDL (`cloud_check_alembic`) or name schemas run only in a
multi-tenant deployment.

The workers cannot write `search_settings`, so they cannot finish an index
swap themselves. The setup swaps, as the owner, a new index that a migration
makes and that can serve at once. A migration whose new index needs a full
reindex before it swaps would never swap on a layer: build a new layer for
it.

At a preview's start, its `api` and `mcp` containers run `python -m
onyx.holos_layer_grant_wait`, which returns once the preview's user may read
`public.alembic_version`, at once for the owner. A member role has no
privileges until the background grants them, so a preview that boots first
waits, up to `HOLOS_LAYER_GRANT_WAIT_SECONDS` (900), and logs "Waiting for the
layer's background to grant this preview's user."

supervisord also runs `python -m onyx.holos_layer_watch`, the program
`holos_layer_watch`, which logs to the container's stdout. It polls the
database every 15 s. When the pair has a successful index attempt, it logs
"The layer's docs are indexed: <n> documents." once and exits 0. A failed
attempt logs "The layer's docs failed to index: <reason>." once, and the watch
continues, since Onyx tries again. Without `HOLOS_LAYER_DOCS_URL` it logs
nothing and exits 0. supervisord restarts it only on an unexpected exit. The
recipe's readiness of `workers` matches the first line.

## What a preview can do with the shared data

The previews of a layer share its data by design, so a member can still read
and change all of it: other previews' uploads and chats, and the documents in
the indexes. It cannot change the layer itself:

- PostgreSQL: `onyx_member` has `SELECT`, `INSERT`, `UPDATE` and `DELETE` on
  the tables of `public`, and `USAGE` and `SELECT` on the sequences, so
  `nextval` but not `setval`. It owns nothing, so it cannot create, alter,
  drop or truncate a table. It only reads `alembic_version`, the layer's
  schema revision, and `search_settings`, which names the indexes the
  background makes and drops. Nobody but the owner can create in `public`. A
  preview runs no migrations. A preview's admin change of the search
  settings fails.
- Bucket: the bucket's own user can use its one bucket only.
- OpenSearch: `onyx_member` reads and writes the documents of the
  `danswer_chunk*` indexes and uses the search pipeline and point-in-time
  searches. It cannot create, delete or change an index, its mapping or its
  settings, or change the cluster. OpenSearch refuses to delete indexes by a
  wildcard or `_all` to every user (`action.destructive_requires_name`). The
  layer's nginx refuses every request that names `_security`, in its decoded
  path or as sent, to every user but `admin`: OpenSearch lets any user change
  its own password through the security API, and
  `plugins.security.restapi.endpoints_disabled` does not stop that on the
  pinned image.
- Valkey: the user refuses `@admin` commands. It does not refuse `FLUSHALL`,
  `FLUSHDB` and `KEYS`.
- `USER_AUTH_SECRET` is shared: the previews share the users table, and a
  member that can change that table gains nothing from the secret.

One function in `public` runs with its owner's rights, not with the member's:
`migrate_no_auth_data_to_user()`, the trigger function of Onyx's no-auth
migration. The first sign-up runs it. It gives the no-auth placeholder user's
data to the new user, makes that user an admin, and drops itself and its
trigger on `user`. Only the owner may drop the trigger, so as `onyx_member`
that sign-up fails with 500. At each start, while the function exists, the
background makes it `SECURITY DEFINER` and pins its `search_path` to
`public, pg_temp`. It also revokes `EXECUTE` on the function from `PUBLIC`,
so a member cannot put the function on a table of its own and run it as the
owner. The trigger on `user` still fires. After the first sign-up, the
function is gone. The setup's sign-up check fires the trigger as
`onyx_member` and rolls back, so the layer build fails if a change of Onyx
makes this step miss the function. After the first sign-up has dropped the
trigger, the check is a plain insert. The check locks `user` first, so a
real sign-up waits for it. It waits at most 2 s for a lock and tries 3
times. If previews keep `user` busy, as they can when the background
restarts, the check is skipped at that start with a warning, and the setup
continues. At a layer build no preview runs, so the check runs.

A member can still change its own PostgreSQL password with `ALTER ROLE`, which
locks out the other previews until the layer's admin sets it again. The
OpenSearch admin password must pass OpenSearch's strength check; 32 random
letters and digits do.

## The app image

`app/Dockerfile` builds the `api` and `mcp` image of a preview. It installs the same requirements as `backend/Dockerfile`,
and leaves out what a preview does not use:

- **No browser.** Chromium, its OS libraries and Playwright's Node.js driver
  are about 1 GB. Only the web connector and the open_url tool's fallback use
  them. The web connector runs in the shared data's background, which keeps
  `onyx-backend`. The image sets `OPEN_URL_PLAYWRIGHT_FALLBACK_ENABLED=false`.
- **Smaller site-packages.** No test suites, pip, litellm's proxy UI or
  hf_xet, only the Google discovery documents that Onyx builds clients from,
  and stripped shared libraries.
- **Bytecode at build.** The build imports `onyx.main` and
  `onyx.mcp_server_main` once, so the image holds the bytecode of each module
  they load. A cold start then does not compile them, which halves the
  import time of the api.

| Image | Compressed | Unpacked | Import of `onyx.main`, cold |
| --- | --- | --- | --- |
| `backend/Dockerfile`, target `runtime` | 672 MiB | 2.0 GiB | 66 s |
| `app/Dockerfile` | 288 MiB | 1.1 GiB | 20 s |

`ONYX_VERSION`, which the footer and `/api/version` show, is the branch
(`ONYX_GIT_REF`) unless the build sets it. The Holos images workflow sets
both to the branch it builds. A local build sets the branch with
`--build-arg ONYX_GIT_REF="$(git branch --show-current)"`; without it, the
footer shows "Onyx Development".

## Images of a pull request

The Holos PR images workflow (`.github/workflows/holos-pr-images.yml`) runs
when a pull request to `holos` is opened, reopened or gets a new head. It
builds these images from the head commit, not from the merge commit:

| Image | Built from | Use in a preview |
| --- | --- | --- |
| `ghcr.io/holos-run/onyx-app:sha-<head sha>` | `app/Dockerfile` | The api and mcp of the preview. |
| `ghcr.io/holos-run/onyx-web:sha-<head sha>` | `web/Dockerfile` | The web server. By convention it has the same tag as `onyx-app`. |
| `ghcr.io/holos-run/onyx-backend:sha-<head sha>` | `backend/Dockerfile` | The background of the shared data, when the pull request needs data of its own. Built only when the pull request changes a migration or `.holos/preview.yaml`. |

- `onyx-app` has the label `run.holos.capabilities.schema`
  ([The recipe](#the-recipe)). The Holos images workflow sets it too. The build
  stops when the migrations have two newest revisions, since `alembic upgrade
  head` would stop too.
- Each image has one tag, `sha-` and the full 40-character sha of the head.
  A tag is written once: the workflow does not build an image whose tag
  exists, such as on a re-run or on a `holos-*` branch, which the Holos images
  workflow builds too.
- The images of a head are ready when the tags of `onyx-app` and `onyx-web` exist. A controller sends a
  HEAD request for the manifest of each tag. When both return 200, it asks
  the cluster for a preview. The HEAD request accepts the OCI image
  index media type, since the build pushes an index. A failed build leaves a
  tag missing, so the head never becomes ready.
- The packages are public, so a cluster pulls them and a controller checks
  them with no credential. If the organization's package settings ever make a
  new package private, make it public once by hand.
- The workflow builds only a pull request whose head branch is on this fork.
  It skips a pull request from another repository, so the push credential
  never builds outside code.
- A new head cancels the build of an older head of the same branch, and
  never the build of the newest head.
- `onyx-web` holds `web/src/ee`, which is under the Onyx Enterprise License.
  Its license label is `NOASSERTION`, as upstream's web image. The
  Enterprise License permits use for development and testing only.

## No downloads at runtime

- The backend image holds the nomic and granite tokenizers and tiktoken's
  `cl100k_base`. The model-server image holds the granite weights at the
  revision `shared_configs/embedding_models.py` pins.
- `HF_HUB_OFFLINE=1` keeps the Hugging Face libraries off huggingface.co.
- `LITELLM_LOCAL_MODEL_COST_MAP=True` keeps litellm from fetching its cost map
  from GitHub at import.
- `ONYX_AIRGAPPED=true` skips Onyx's fetches of LLM configs, price tables and
  release notes from GitHub.
- `DISABLE_TELEMETRY=true` turns off Onyx's telemetry.

Left as it is, and refused by the egress allow list if reached:

- `tiktoken.encoding_for_model` for an embedding provider other than the
  self-hosted one, such as OpenAI's, can fetch an encoding other than
  `cl100k_base`. The demo embeds with the self-hosted model.
- The admin page that lists Onyx versions asks Docker Hub.
- Connectors fetch what they index. In a preview, the shared data's workers do the indexing.

## The web image

A preview runs `onyx-web`, which the Holos PR images workflow builds from `web/` of the
pull request. The image holds the code of both the Community and the Enterprise
editions: without a contract with DanswerAI, the Enterprise features may not be used
outside personal development or testing.

- These files never set an Enterprise switch: not
  `NEXT_PUBLIC_ENABLE_PAID_EE_FEATURES` (a build-time value in the web image),
  and no license. The backend built from this fork has no `ee.onyx`, so it runs
  as the Community Edition.
- If DanswerAI asks, the fork strips the remaining Enterprise pieces from what
  it ships.

## Sign-in behind the Holos gate

A preview sits behind the cluster's gate, which signs the
person in through Keycloak and admits only people with a role in its
project. Onyx then signs that person in too, with no password prompt of its
own. It is a fork patch, off by default.

The gate strips any client-sent `Authorization`, `Proxy-Authorization` and
`X-Auth-Request-*` headers. It then sets `X-Auth-Request-Email`,
`X-Auth-Request-User` and `X-Auth-Request-Preferred-Username` for the person
it signed in.

| Variable | Read by | Value |
| --- | --- | --- |
| `ONYX_TRUSTED_IDENTITY_HEADER` | `api`; `app` (nginx) checks only that it is set | The header with the person's email: `X-Auth-Request-Email`. Unset or blank: off. |
| `ONYX_TRUSTED_NAME_HEADER` | `api` | Optional. The header with the user name, Keycloak's `preferred_username`: `X-Auth-Request-Preferred-Username`. |
| `AUTH_COOKIE_NAME` | `api`; `app` (nginx) | Optional. The name of Onyx's session cookie. Default: `fastapiusersauth`. Set it on both, or not at all: nginx sends a page load without this cookie to the sign-in. Letters, digits and `_` only. |

With `ONYX_TRUSTED_IDENTITY_HEADER` set:

1. The nginx sends a person with no session to the sign-in,
   `/api/auth/trusted-header/login`. The script
   `nginx/40-onyx-trusted-header.sh` turns this on when the container starts.
   nginx's `/docker-entrypoint.sh` runs it. Without the variable, the nginx
   serves Onyx's own login page.
   - The first load of a page with no session cookie goes to the sign-in,
     with the page's path and query in `next` (`_rsc` removed). A page load is
     a `GET` or `HEAD` with `Sec-Fetch-Mode: navigate`. A client that sends no
     `Sec-Fetch-Mode` counts when it accepts `text/html` and sends no `RSC`
     header. Paths under `/api`, `/auth`, `/_next`, `/scim`, `/mcp` and
     `/.well-known` are not pages. The first load thus shows the page with
     no reload.
   - A page load of `/auth/login` or `/auth/signup`, the pages where Onyx's
     web sends a person with no session, goes to the sign-in with the same
     query, so `next` stays.
   - A Next.js client-side fetch of `/auth/login` or `/auth/signup` (an `RSC`
     header or an `_rsc` query) gets `204`. A fetch cannot complete a
     sign-in: before this, the page stayed blank until a reload. Next.js loads
     a URL whose response is not RSC as a document, which then gets the
     redirect. This covers a session cookie that the api no longer accepts.
   - nginx encodes `next` with njs, the module that the nginx image ships
     (`nginx/trusted-header.js`).
2. The api's `GET /auth/trusted-header/login` reads the email from the header.
   A missing, empty, repeated or invalid address gets 401. It finds the user,
   or creates one, as a magic link sign-in does
   (`UserManager.magic_link_login`): a new user is verified, has a random
   password that nobody holds, and gets the sign-up defaults. The first user
   of a layer becomes its admin. A user with no name gets the user name from
   `ONYX_TRUSTED_NAME_HEADER`, if set and sent once, read as UTF-8. A disabled
   user gets 403. An invite-only workspace refuses an address it did not
   invite. A browser that is refused goes to Onyx's `/auth/error` page;
   other clients get the JSON error.
3. The api sets Onyx's normal session cookie, as a password sign-in does, and
   redirects with 302 to `next`. A `next` that is not a path on the same site,
   such as `//host` or `https://host/`, becomes `/`.

Without the variable, the api has no such route, and nothing reads the
headers. nginx passes the `X-Auth-Request-*` headers that arrive to the api
unchanged, and never adds them.

**Trust.** The api believes the header as it is. Turn this on only when the
gate is the only path to the preview, so no client can send the header
itself.

- Any path to the app that skips the gate, such as a direct host name, the
  router or the private network, lets anyone sign in as any user, admin
  included. Make sure there is none before you turn this on.
- The previews of a layer share its users. A person who passes the gate signs
  in to the layer's account with the same email, in every preview of the
  layer. So Keycloak's emails must be verified. The gate refuses an
  unverified email.
- The first user of a layer becomes its admin, as with any sign-up.
- The switch has no effect with an `onyx-nginx` image older than the script.

**Sign-out.** Onyx's sign-out ends the Onyx session, then opens
`/auth/login`, which signs the person in again at once. To sign out, sign out
of the gate.

**Turn it on.** The recipe sets both variables on `app` and `api`, and
`AUTH_TYPE` stays `basic`. It needs no schema change and no migration.

## SKIP_SETUP_ONYX_ON_STARTUP

The variable is a fork patch. It is documented in
`deployment/docker_compose/env.template` (and its copy that a hook keeps in
`cli/internal/deploy/deployfiles/embedded/`), which the env drift check reads, and
here. It is not in the Helm chart or in `documentation/`, so the fork differs
from upstream in as few files as possible, which keeps rebases simple.

The `HOLOS_LAYER_*` variables of [The setup of the shared data](#the-setup-of-the-shared-data) are
documented in the same two `env.template` files, for the same check.

## Updating after a rebase

- Keep `model-server/Dockerfile` equal to `backend/Dockerfile.model_server` in
  its base digest, uv, copied files and model revision. Its build fails if
  `requirements/model_server.txt` no longer pins the torch version of its CPU
  wheel.
- Move the pinned `ghcr.io/holos-run/*` images in
  `.holos/preview.yaml` to the new branch, then
  pin them by digest once the workflow has published them.
