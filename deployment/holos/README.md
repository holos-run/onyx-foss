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

The distro renders these kinds into the `holos-api` namespace. The files
here are the records that the distro renders, kept next to the code that
runs in them. Change both together.

## Layers

A layer holds workloads and data services that one or more stacks share.
An Onyx stack lists two shared layers, lowest first, and then its own app
layer:

1. `onyx-data`: data that does not depend on other data.
2. `onyx-workers`: the workers, which depend on the data.
3. The stack's own layer (the stack kind `onyx-app`, a later item): app,
   api, web, mcp and model.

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

### Differences from deployment/fly

- The containers of a layer are one Substrate actor. In `deployment/fly`,
  RustFS, OpenSearch and the background are three apps.
- The bucket is in the project's RustFS that holos-api runs. The layer has
  no RustFS of its own.
- The layer does not give the `HOLOS_MEMBER_*` keys. The setup does not
  scope credentials for members, and the workers use the owner's
  credentials of each data service. Stacks do not get them.
- `REQUESTS_CA_BUNDLE` and its kin point at the egress gateway's trust
  bundle, which holos-api mounts in the actor.
