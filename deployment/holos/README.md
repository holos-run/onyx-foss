# Onyx on the Holos API

This directory runs Onyx on the Holos API (holos-run/holos-api). It is
separate from `deployment/fly/`, which runs Onyx with flyctl on machines-api.
The two share no records, kinds, names or credentials. They share only the
images that the Holos images workflow builds
(`.github/workflows/holos-images.yml`) and the scripts in those images.

| File | What it is |
| --- | --- |
| `kinds/onyx-data.yaml` | The layer kind `onyx-data`, role `data`: the Postgres, Valkey, bucket and OpenSearch of one schema revision. |
| `kinds/onyx-workers.yaml` | The layer kind `onyx-workers`, role `workers`: the Celery workers, beat and the indexing model server. It depends on `onyx-data`. |
| `kinds/onyx-app.yaml` | The stack kind `onyx-app`: one Onyx preview, with nginx, the api, MCP, web and the inference model server. It depends on `onyx-data` and `onyx-workers`. |

The distro renders these kinds into the `holos-api` namespace. The files
here are the records that the distro renders, kept next to the code that
runs in them. Change both together.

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
  - `app`: nginx on port 80, from `deployment/fly/layer-opensearch/`. It
    sends requests to OpenSearch on `127.0.0.1:9200`, answers the readiness
    probe `/_holos/ready`, and refuses the security API to all users except
    `admin`.
  - `opensearch`: one OpenSearch node, configured as in
    `deployment/fly/layer-opensearch/compose.yaml`. The index is on a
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

The background needs no change for this. The log line already exists for
the fly layer workflow, and the Holos API reads logs. A readiness probe in
the background was not added, because the background answers no requests.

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
  builds (`deployment/fly/app/Dockerfile`).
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
on one network, as `deployment/fly/compose.preview.yaml` runs them on one
fly Machine:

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
container, as `deployment/fly` sets `REQUESTS_CA_BUNDLE` by hand.

#### Credentials

The `api` and `mcp` containers take the secret `onyx-member` of the data
layer: member credentials of the layer's Postgres, Valkey, bucket and
OpenSearch, in the names that Onyx reads. A stack takes only a secret that
the layer gives to the role `stack`. The data layer gives its owner secret
`onyx` to the `workers` role only, so no stack gets the owner credentials.

The members are those of `deployment/fly` ("What a member can do"), made
the same way: holos-api generates the passwords as the data layer's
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

### Differences from deployment/fly

- The containers of a layer are one Substrate actor. In `deployment/fly`,
  RustFS, OpenSearch and the background are three apps.
- The bucket is in the project's RustFS that holos-api runs. The layer has
  no RustFS of its own.
- The setup makes the members' PostgreSQL role itself, where on fly the
  platform makes it. The layer gives no `HOLOS_MEMBER_S3_*`: RustFS's admin
  API is holos-api's alone, and the bucket's user is scoped already.
- Valkey's user refuses `@admin` commands, but not `FLUSHALL`, `FLUSHDB`,
  `KEYS` and the others that the fly layer's ACL refuses.
- `REQUESTS_CA_BUNDLE` and its kin point at the egress gateway's trust
  bundle, which holos-api mounts in the actor.
