# Onyx on the Holos API

This directory runs Onyx on the Holos API (holos-run/holos-api). The Holos
images workflow (`.github/workflows/holos-images.yml`) builds the images from
the `holos` branch, and the Holos PR images workflow builds those of a pull
request ([Images of a pull request](#images-of-a-pull-request)).

| File | What it is |
| --- | --- |
| `kinds/onyx-data.yaml` | The layer kind `onyx-data`, role `data`: the Postgres, Valkey, bucket and OpenSearch of one schema revision. |
| `kinds/onyx-workers.yaml` | The layer kind `onyx-workers`, role `workers`: the Celery workers, beat and the indexing model server. It depends on `onyx-data`. |
| `kinds/onyx-app.yaml` | The stack kind `onyx-app`: one Onyx preview, with nginx, the api, MCP, web and the inference model server. It depends on `onyx-data` and `onyx-workers`. |
| `app/` | The image `onyx-app`: the api and mcp containers of a stack. |
| `nginx/` | The image `onyx-nginx`: the container `app` of a stack. |
| `model-server/` | The image `onyx-model-server`: the model server of a stack and of the workers layer. |
| `schema_version.py` | Prints the version of the database schema, which the image workflows put in a label of `onyx-app`. |
| `../../.holos/preview.yaml` | The recipe: what a preview runs, in terms of a cluster's capabilities ([The recipe](#the-recipe)). |
| `layer-opensearch/` | The image `onyx-layer-opensearch-nginx`: nginx in front of the data layer's OpenSearch. |

The distro renders these kinds into the `holos-api` namespace. The files
here are the records that the distro renders, kept next to the code that
runs in them. Change both together.

## The recipe

`.holos/preview.yaml` says what a preview of a pull request runs, in terms of
the capabilities that a Holos cluster offers. It takes the place of the three
kinds, which stay until the previews that use them have moved. The contract of
the file is in
[the distro's page for app teams](https://github.com/holos-run/distro/blob/main/docs/pull-request-previews.md).

| Part of the recipe | What it is | In the kinds |
| --- | --- | --- |
| `shared`: `db`, `cache`, `files`, `search` | A PostgreSQL database, a Valkey, a bucket and an OpenSearch. The platform runs them and makes their logins. | `onyx-data` |
| `shared.workloads`: `workers` | `background` and `indexing`. It takes the admin logins for the setup, and then the writers' logins. | `onyx-workers` |
| `modelAccess`: `model` | The platform's model gateway, for `workers` and `app` | the credential `anthropic-api-key` |
| `workloads`: `app` | `app` (nginx), `api`, `mcp`, `web` and `model`, with the writers' logins | `onyx-app` |

**Previews share data by schema.** The label `run.holos.capabilities.schema` of
`onyx-app` names the version of the schema: the revision of the newest migration
and a digest of all migrations. Previews with the same version, and with the same
`shared` part in their recipe, share one set of data. Its `background` runs the
`onyx-backend` image of a commit of `holos`. So a pull request that changes the
workers' code and no migration does not show that change. To try it, set
`shared.pullRequest` to the number of the pull request, which gives it data of its
own.

**What differs from the kinds:**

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

## Layers

A layer holds workloads and data services that one or more stacks share.
An Onyx stack lists two shared layers, lowest first, and then its own app
layer:

1. `onyx-data`: data that does not depend on other data.
2. `onyx-workers`: the workers, which depend on the data.
3. The stack's own containers (the stack kind `onyx-app`): app, api, mcp,
   web and model.

A workload depends only on layers below its own layer.

Create the two layers of a schema revision with `CreateLayer` of
`holos.api.v1.LayerService`. Give the alembic revision at the head of
`backend/alembic/versions/` as the parameter `schema` and as the schema
revision. These are the `layer` fields of the two requests, in project `p`:

```json
{"kind": "projects/p/kinds/onyx-data", "parameters": {"schema": "6fb778103ec0"}, "schemaRevision": "6fb778103ec0"}
{"kind": "projects/p/kinds/onyx-workers", "dependsOn": ["projects/p/layers/onyx-6fb7-data"], "schemaRevision": "6fb778103ec0"}
```

`ListLayers` with the filter `schema_revision = "6fb778103ec0"` finds the
layers of the revision, and `state = STATE_READY` finds the ready ones.

To run a fork commit other than the kind's, give the layer's `images`, by
container name. Each image must be pinned by digest and come from a
registry that the platform allows.

### onyx-data

holos-api makes:

- `db`, a PostgresInstance, `cache`, a ValkeyInstance, and `files`, a Bucket
  in the project's RustFS. Each has its own CA and credentials.
- One Substrate actor, `layer-<layer>`, with two containers:
  - `app`: nginx on port 80, from `layer-opensearch/`. It
    sends requests to OpenSearch on `127.0.0.1:9200`, answers the readiness
    probe `/_holos/ready`, and refuses the security API to all users except
    `admin`.
  - `opensearch`: one OpenSearch node, configured in
    `kinds/onyx-data.yaml`. The index is on a
    durable directory of 1 GiB. The admin password is a value that the
    platform makes once for the layer (`generated`).
- The secret `onyx`, which only the `workers` role takes (`takerRoles`). It
  holds the owner credentials of each data service, so no stack gets it.
  Scoped credentials for stacks are a later item. Its keys are the names
  that Onyx reads:

| Keys | Value |
| --- | --- |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `DATABASE_CA_PEM` | The layer's Postgres, by TLS passthrough. Onyx verifies the server (`verify-full`) and starts TLS directly. |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_PASSWORD`, `REDIS_CA_PEM` | The layer's Valkey, by TLS passthrough. `REDIS_CA_PEM` turns on TLS. |
| `FILE_STORE_BACKEND`, `S3_ENDPOINT_URL`, `S3_AWS_ACCESS_KEY_ID`, `S3_AWS_SECRET_ACCESS_KEY`, `S3_FILE_STORE_BUCKET_NAME`, `AWS_REGION_NAME` | The layer's bucket in the project's RustFS, at its in-project name over HTTP. The user can use this bucket only. The bucket exists, so Onyx does not make one. |
| `OPENSEARCH_HOST`, `OPENSEARCH_REST_API_PORT`, `OPENSEARCH_USE_SSL`, `OPENSEARCH_ADMIN_USERNAME`, `OPENSEARCH_ADMIN_PASSWORD` | The layer's actor at its in-project name, port 80, over HTTP, as `admin`. |
| `USER_AUTH_SECRET` | Signs Onyx's tokens. All stacks of the layer share it. |

The layer is ready when the probe of `app` answers and the data services
are ready. On gVisor, the first start of OpenSearch can take more than 4
minutes, so the start polls the probe for 480 s.

### onyx-workers

holos-api makes one Substrate actor, `layer-<layer>`, with two containers:

- `background`: the backend image. It runs
  `backend/scripts/holos_layer_background.sh`, which runs
  `alembic upgrade head`, then `python -m onyx.holos_layer_setup`, then
  Onyx's supervisord with the Celery workers, beat and
  `holos_layer_watch`. It takes all keys of the secret `onyx` from the data
  layer.
- `indexing`: the model server on `127.0.0.1:9000`. The background uses it
  for indexing and inference.

#### More than 32 variables

Agent Substrate takes at most 32 variables in a container's env, each value
at most 32 KiB, and has no env from a secret. The background has 42: its 11,
the 26 keys of `onyx` and the 5 egress TLS variables. The stack's `api` and
`mcp` have 37 and 38 with the 22 keys of `onyx-member`. For a container of
more than 32, holos-api packs every variable but `PATH`, `HOME`, `LANG`,
`LC_ALL`, `TZ`, the TLS variables and names that are not shell identifiers
into one variable, `HOLOS_ENV`: one line `export NAME='value'` for each
(holos-run/holos-api, `internal/substrate/envpack.go`). The commands of
`background`, `api` and `mcp` unpack it first, with

```sh
if [ -n "${HOLOS_ENV:-}" ]; then eval "$HOLOS_ENV"; unset HOLOS_ENV; fi
```

`holos_layer_background.sh` runs the same line, so it works with or without
the kind's wrapper. Every other container has far fewer than 32 and is not
packed, so its image's own entrypoint needs no change. A new container that
takes a secret must run the same line before its process, or stay within 32.

The setup makes the Anthropic LLM provider with a placeholder key and the
`holos.run docs` web connector. The egress gateway replaces the key with
the project's credential `anthropic-api-key` in `x-api-key`. The key does
not go into the actor. The kind's egress allows `holos.run` on port 443.

#### Readiness

The layer is ready when the background's log has this line:

```text
The layer's docs are indexed: <n> documents.
```

`holos_layer_watch` writes it once, after the setup and the first
successful index. holos-api reads the actor's log from its Substrate worker
pod and matches the pattern of `readiness.logMatch`. A layer that is not
ready in 60 minutes fails.

The background needs no change for this. A readiness
probe is not possible, because the background answers no requests.

#### The layer's setup

`python -m onyx.holos_layer_setup` runs at each start of the background, before
supervisord. Nothing else can do these steps: only the background reaches the
layer's PostgreSQL, and only previews run an api. Each step is idempotent. The
variables are in the kind `onyx-workers`. A step is off when its variables are
unset.

1. `setup_onyx` for the default schema, and the file store's bucket.
2. With `HOLOS_LAYER_LLM_PROVIDER` (`anthropic`) and `HOLOS_LAYER_LLM_MODEL`
   (`claude-haiku-5-5`): one LLM provider named `Anthropic`, as the admin page
   makes it, with the API key `placeholder`. The egress gateway puts the real
   key in `x-api-key`; no real key is stored. The model is visible and is the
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
4. With the `HOLOS_MEMBER_*` keys of the secret `onyx`: the members' scoped
   credentials ([What a member can do](#what-a-member-can-do)). It makes the
   member role, as the owner, grants it DML on the `public` schema and sets the
   default privileges for tables the owner makes later, then makes the
   OpenSearch user as `admin` through its admin API. The log says "The layer's
   members' credentials are scoped." Then it connects as `onyx_member` and
   creates a user, as a sign-up does, and always rolls it back. The log says
   "The layer's members can create a user: onyx_member." If the member cannot,
   the error says "A member of the layer (onyx_member) cannot create a user"
   and gives the database's reason. If previews keep `user` busy, the check is
   skipped with a warning ([What a member can do](#what-a-member-can-do)). A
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
readiness of `onyx-workers` matches the first line verbatim.

#### What a member can do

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

## Stacks

A stack is one Onyx preview. Create it with `CreateStack` of
`holos.api.v1.StackService`, from the kind `onyx-app`, on the two layers of
its schema revision, lowest first. This is the `stack` field of the
request, in project `p`:

```json
{
  "kind": "projects/p/kinds/onyx-app",
  "layers": ["projects/p/layers/onyx-6fb7-data", "projects/p/layers/onyx-6fb7-workers"],
  "image": "ghcr.io/holos-run/onyx-app:sha-<commit>@sha256:<digest>",
  "labels": {"pr": "42"}
}
```

- `image` goes into the `api` and `mcp` containers (`takesStackImage`). It
  is the `onyx-app` image of the branch, which the Holos images workflow
  builds (`app/Dockerfile`).
- Give each image by digest. holos-api refuses a tag alone. The tag can
  stay in front of the digest, as above. Get the digest from the push
  (`docker buildx build --push --metadata-file`), or with
  `docker buildx imagetools inspect ghcr.io/holos-run/onyx-app:sha-<commit>`.
- `images` can replace the `web` image (`imageReplaceable`) for a branch
  that changes `web/`: `{"web": "<image>@sha256:<digest>"}`. An entry for
  `api` or `mcp` wins over `image`.
- `labels` are yours, such as the pull request. `ListStacks` with the filter
  `labels.pr = "42"` finds the stack of a pull request, and
  `layers:"projects/p/layers/onyx-6fb7-data"` the stacks of a layer.

holos-api refuses the create until both layers are `READY`, and refuses
layers in the wrong order or of the wrong roles.

### onyx-app

holos-api runs one Substrate actor, `stack-<stack>`, with five containers
on one network:

| Container | Image | What it does |
| --- | --- | --- |
| `app` | `onyx-nginx` at `0938fdc` | nginx on port 80, where the router sends the actor's traffic. It has no command, so the image's entrypoint turns on the trusted header sign-in. Its args run nginx as one process. |
| `api` | The stack's `image` | Waits for the member grants (`onyx.holos_layer_grant_wait`), then runs uvicorn on `127.0.0.1:8080`. |
| `mcp` | The stack's `image` | Waits for the grants, then runs the MCP server on `127.0.0.1:8090`. |
| `web` | DanswerAI's `onyx-web-server`, or the stack's `images.web` | The web server on `127.0.0.1:3000`. |
| `model` | `onyx-model-server` | The inference model server on port 9000. |

`api`, `mcp` and `web` get `WEB_DOMAIN`, the stack's URI, from `stackURI`.

The probe of `app` is `/api/health` through nginx, so the stack is ready,
and a woken stack answers, only when the api answers. The start polls for
540 s.

The stack runs no migrations and no `setup_onyx`
(`SKIP_SETUP_ONYX_ON_STARTUP`): the layers did that once for every stack of
the revision. The egress gateway puts the project's `anthropic-api-key` in
the api's calls to Anthropic. The key does not go into the actor. Because
of that https rule, holos-api mounts the egress gateway's trust bundle and
sets `REQUESTS_CA_BUNDLE`, `SSL_CERT_FILE` and their kin to it in every
container.

#### Credentials

The `api` and `mcp` containers take the secret `onyx-member` of the data
layer: member credentials of the layer's Postgres, Valkey, bucket and
OpenSearch, in the names that Onyx reads. A stack takes only a secret that
the layer gives to the role `stack`. The data layer gives its owner secret
`onyx` to the `workers` role only, so no stack gets the owner credentials.

The members have limited rights ([What a member can do](#what-a-member-can-do)).
holos-api generates the passwords as the data layer's
generated values, the data layer gives them to the workers in `onyx` as
`HOLOS_MEMBER_*`, and the background's setup, as the owner, makes the
members at each start, then runs its workers with their credentials.
`onyx-member` is one secret for every stack of the layer, not one per stack.

| Service | Member | Made by |
| --- | --- | --- |
| PostgreSQL | `onyx_member`: DML on Onyx's tables, no DDL | the setup, with the owner's `CREATEROLE`, which the platform's graph gives |
| OpenSearch | `onyx_member`: Onyx's documents, no index or security admin | the setup, as `admin` |
| Bucket | the bucket's own user, limited to the one bucket | holos-api, with the bucket |
| Valkey | the instance's one user, without `@admin` commands | the platform's graph |

holos-api refuses a secret given to stacks that holds the owner's login of
a Postgres. The PostgreSQL step needs the backend image of the fork's
`holos` branch that makes the role itself (`put_postgres_member_role`): an
older image waits for a role that nobody makes, and the layer fails.

#### Sign-in

`ONYX_TRUSTED_IDENTITY_HEADER=X-Auth-Request-Email` and
`ONYX_TRUSTED_NAME_HEADER=X-Auth-Request-Preferred-Username` are set on
`app` and `api`. The api reads the headers, and nginx sends the login page
to the api's trusted header sign-in. The
platform's gate signs the person in, removes the client's copies of the
`X-Auth-Request-*` headers, and sets them. The gate must be the only path
to the stack: a request that goes around it can claim any email and become
that user. holos-api serves the stack's URI,
`https://<stack>-<project>.<zone>`, through the gate only. The gate is a
later item of the Holos API. Until it lands, nothing serves the URI, and a
stack is reached only at its in-project name from inside the cluster.

## The app image

`app/Dockerfile` builds the `api` and `mcp` image of a preview. It installs the same requirements as `backend/Dockerfile`,
and leaves out what a preview does not use:

- **No browser.** Chromium, its OS libraries and Playwright's Node.js driver
  are about 1 GB. Only the web connector and the open_url tool's fallback use
  them. The web connector runs in the workers layer's background, which keeps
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
| `ghcr.io/holos-run/onyx-app:sha-<head sha>` | `app/Dockerfile` | The `image` of the preview stack: its api and mcp. |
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
  the Holos API for a preview stack. The HEAD request accepts the OCI image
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
- Connectors fetch what they index. In a preview, indexing runs in the layer.

## The web image

`onyxdotapp/onyx-web-server` is DanswerAI's build of `onyx-dot-app/onyx`, not of
this fork. Its labels say `org.opencontainers.image.licenses=NOASSERTION`, and
that it holds the code of both the Community and the Enterprise editions:
without a contract with DanswerAI, the Enterprise features may not be used
outside personal development or testing.

- Holos does not publish it for a stack to run by default. The kind `onyx-app` names
  DanswerAI's image by digest.
- These files never set an Enterprise switch: not
  `NEXT_PUBLIC_ENABLE_PAID_EE_FEATURES` (a build-time value in the web image),
  and no license. The backend built from this fork has no `ee.onyx`, so it runs
  as the Community Edition.
- If DanswerAI asks, the fork strips the remaining Enterprise pieces from what
  it ships.

The web image and the api come from the same upstream commit:
`nightly-latest-20261204` is labelled with `onyx-dot-app/onyx` revision
`181eea91`, "fix(llm): complete Bedrock model catalog coverage across AWS
regions (#19046)", which is the mirror commit this branch starts from. They
still differ in what the mirror and the fork change: the mirror strips the
Enterprise backend, and the fork adds its own commits. Each rebase brings a
new skew to check.

## Sign-in behind the Holos gate

A preview can sit behind the Holos API's gate: an oauth2-proxy that signs the
person in through Keycloak and admits only people with a role in the stack's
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
  layer. So Keycloak's emails must be verified. oauth2-proxy refuses an
  unverified email by default; keep it so.
- The first user of a layer becomes its admin, as with any sign-up.
- The switch has no effect with an `onyx-nginx` image older than the script.

**Sign-out.** Onyx's sign-out ends the Onyx session, then opens
`/auth/login`, which signs the person in again at once. To sign out, sign out
of the gate.

**Turn it on.** The kind `onyx-app` sets both variables on `app` and `api`, and
`AUTH_TYPE` stays `basic`. A stack needs no schema change and no migration.

## SKIP_SETUP_ONYX_ON_STARTUP

The variable is a fork patch. It is documented in
`deployment/docker_compose/env.template` (and its copy that a hook keeps in
`cli/internal/deploy/deployfiles/embedded/`), which the env drift check reads, and
here. It is not in the Helm chart or in `documentation/`, so the fork differs
from upstream in as few files as possible, which keeps rebases simple.

The `HOLOS_LAYER_*` variables of [The layer's setup](#the-layers-setup) are
documented in the same two `env.template` files, for the same check.

## Updating after a rebase

- Keep `model-server/Dockerfile` equal to `backend/Dockerfile.model_server` in
  its base digest, uv, copied files and model revision. Its build fails if
  `requirements/model_server.txt` no longer pins the torch version of its CPU
  wheel.
- Move the web image to the nightly built from the upstream commit the rebase
  starts from, as `<tag>@sha256:<digest>`. Check its
  `org.opencontainers.image.revision` label.
- Move the pinned `ghcr.io/holos-run/*` images in `kinds/` and
  `.holos/preview.yaml` to the new branch, then
  pin them by digest once the workflow has published them.
