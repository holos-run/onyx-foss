# Onyx on fly, for Holos

This directory deploys Onyx with the holos-run fork of `fly` onto machines-api,
which runs each compose service as a container of one Machine, a Substrate
actor. The stock compose in `deployment/docker_compose/` cannot deploy that
way, for the reasons in [Rules](#rules).

Holos does not build or publish the web image of a deploy. See [The web image](#the-web-image).
A pull request gets its own web image. See [Images of a pull request](#images-of-a-pull-request).

| File | What it is |
| --- | --- |
| `compose.standalone.yaml`, `fly.standalone.toml` | A preview that holds its own data (kind `onyx-standalone`). Onyx Lite on the preview's own PostgreSQL. |
| `compose.preview.yaml`, `fly.preview.toml` | A preview that joins a persistence layer (kind `onyx-app`). |
| `layer-rustfs/` | The layer's RustFS, app `<layer>-rustfs` (kind `onyx-data`): `compose.yaml`, `fly.toml`, and the `Dockerfile` and `nginx.conf` of its nginx. See [The layer apps](#the-layer-apps). |
| `layer-opensearch/` | The layer's OpenSearch, app `<layer>-opensearch` (kind `onyx-data`), laid out the same way. |
| `compose.layer-background.yaml`, `fly.layer-background.toml` | The layer's Celery workers and indexing model server, app `<layer>-background` (kind `onyx-data`). |
| `app/Dockerfile` | `ghcr.io/holos-run/onyx-app`: the api and mcp image of a preview and of the live app. It is the backend without a browser, with smaller site-packages and the bytecode of the modules it loads at start. See [The app image](#the-app-image). |
| `nginx/Dockerfile` | `ghcr.io/holos-run/onyx-nginx`: nginx with Onyx's config from `deployment/data/nginx`, rendered for upstreams on `127.0.0.1`, and the switch of [Sign-in behind the Holos gate](#sign-in-behind-the-holos-gate). |
| `model-server/Dockerfile` | `ghcr.io/holos-run/onyx-model-server`: the model server with CPU torch and the default embedding model in the image. |
| `../../.github/workflows/holos-images.yml` | Builds the `ghcr.io/holos-run/*` images on a push to `holos` or a `holos-*` branch, tagged with the branch and `sha-<long sha>`: `onyx-nginx`, `onyx-model-server`, `onyx-backend` (`backend/Dockerfile`, target `runtime`), `onyx-app` (`app/Dockerfile`), `onyx-layer-rustfs-nginx` and `onyx-layer-opensearch-nginx` (the `Dockerfile` of `layer-rustfs/` and `layer-opensearch/`). |
| `../../.github/workflows/holos-pr-images.yml` | Builds `onyx-app` and `onyx-web` for each head of a pull request to `holos`, tagged `sha-<head sha>`. See [Images of a pull request](#images-of-a-pull-request). |

Every image in the compose files is pinned as `<tag>@sha256:<digest>`. The two
`ghcr.io/holos-run/*` images there are the Holos images workflow's build of a
fork commit, tagged `sha-<commit>`.

The workflow also builds the images that `fly deploy` builds from these files:
the backend, and the nginx of the layer's RustFS and OpenSearch. The layer
workflow runs no docker builds, so it deploys the layer apps with `fly deploy
--image ghcr.io/holos-run/<image>:sha-<commit>`, which replaces the image of
the service that has `build`. A person can still `fly deploy` with a local
build, as below.

## Deploy

Deploy from `backend/`. It is the build context of the api image, which
`fly deploy` builds from `backend/Dockerfile`, target `runtime`:

```sh
cd backend
fly apps create <app> --kind onyx-standalone
fly deploy -a <app> --config ../deployment/fly/fly.standalone.toml --ha=false
```

The onyx-standalone kind makes the app's database and writes its fly secrets:
`POSTGRES_HOST`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`,
`POSTGRES_CA_PEM`, `USER_AUTH_SECRET` and `WEB_DOMAIN`. Deploy one Machine
(`--ha=false`), since two would run `alembic upgrade head` on one database at
once.

`backend/compose.standalone.yaml`, `backend/compose.preview.yaml` and
`backend/compose.layer-background.yaml` are symlinks to the files here. flyctl flattens the config it reads, and then
looks for the compose file in the current directory, `backend/`.

For a preview, create the app with `--kind onyx-app --root <layer>` and
deploy with `fly.preview.toml`, which builds `app/Dockerfile`:

```sh
cd backend
fly apps create <app> --kind onyx-app --root <layer>
fly deploy -a <app> --config ../deployment/fly/fly.preview.toml --ha=false \
  --build-arg ONYX_GIT_REF="$(git branch --show-current)"
```

The layer must be built first: its three apps
deployed, `alembic upgrade head` and `setup_onyx` run once. The layer gives the
preview its hosts and credentials; nobody sets them with `fly secrets set`. A
preview is one Machine of 2 CPUs and 8 GB. The kind's cap is 3 CPUs, since a
Machine runs on one of marina's three gVisor workers, which book 4 CPUs each;
at 2 CPUs a layer and two previews fit them with room for a wake
(Preview_Environments, marina-has-room-for-a-layer-and-two-previews).

## The app image

`app/Dockerfile` builds the `api` and `mcp` image of a preview and of the
layer's live app. It installs the same requirements as `backend/Dockerfile`,
and leaves out what a preview does not use:

- **No browser.** Chromium, its OS libraries and Playwright's Node.js driver
  are about 1 GB. Only the web connector and the open_url tool's fallback use
  them. The web connector runs in the layer's background, which keeps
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
both to the branch it builds. A local `fly deploy` sets the branch with
`--build-arg ONYX_GIT_REF="$(git branch --show-current)"`; without it, the
footer shows "Onyx Development".

## The containers

| Container | Image | Listens on | standalone | preview |
| --- | --- | --- | --- | --- |
| `app` | `ghcr.io/holos-run/onyx-nginx` | `:80` | yes | yes |
| `api` | built by `fly deploy` (`build`) | `127.0.0.1:8080` | yes, runs `alembic upgrade head` first | yes, no migration |
| `mcp` | the built image (`image: "."`) | `127.0.0.1:8090` | yes | yes |
| `web` | `onyxdotapp/onyx-web-server` | `127.0.0.1:3000` | yes | yes |
| `model` | `ghcr.io/holos-run/onyx-model-server` | `0.0.0.0:9000` | no | yes |

The nginx container is named `app`. machines-api puts the wake probe on the
container named `app`, and the router sends traffic to port 80. In a preview
the probe is `fly.preview.toml`'s check, `GET /api/health`, which nginx sends
to the api's `/health`: the Machine counts as started, and `fly deploy` waits,
until the api answers, so the first cold start happens during the deploy, not
in front of a reviewer. Its `grace_period` of 540s is the probe's timeout,
after which Substrate crashes the actor; it stays under the 10 minutes
machines-api waits for one resume. While a preview wakes, a person who opens
it sees machines-api's waking page, which reloads itself until the app
answers. The other
containers listen on loopback alone, except the model server: Onyx hard-codes
its bind address to `0.0.0.0`. That is accepted. The router sends only port 80
to the actor, and the model server holds no data and needs no credentials: it
answers embedding requests, without authentication.

### gutenberg-mcp

The plans of both Onyx kinds list gutenberg-mcp, an MCP server that Onyx's
agents call. It is deferred for onyx-standalone and onyx-app alike: it is
not in either compose, and neither kind allows its egress to `gutendex.com` and
`www.gutenberg.org`, because there is no image of it in a
registry machines-api copies from (`ghcr.io/holos-run/*`,
`docker.io/onyxdotapp/*`). To add it:

1. Build `cyanheads/gutenberg-mcp-server` to `ghcr.io/holos-run/gutenberg-mcp`.
2. Add a `gutenberg` service with that image, listening on `127.0.0.1:3010`.
3. Set `MCP_SERVER_ALLOW_PRIVATE_NETWORK=true` and `MCP_SERVER_ALLOW_LOOPBACK=true`
   on `api`, since Onyx refuses an MCP server on a loopback address otherwise.
4. Allow `gutendex.com` and `www.gutenberg.org` in the kind's egress.

The persistence layer runs the Celery `background` workers, the indexing model
server, `alembic upgrade head` and `setup_onyx`, once for every preview on it.
A preview sets `SKIP_SETUP_ONYX_ON_STARTUP=true`, and its api command has no
migration. In place of `setup_onyx`, the api loads the self-hosted embedding
model on its model server in a background thread. Thus the first question does
not wait about 50 s for the model to load, and the api's start and `/health` do
not wait for it.

## Rules

flyctl and machines-api set these limits. The files keep them.

- **One build.** Only one service may have `build`. `api` builds, and `mcp`
  runs the same image with `image: "."`, which flyctl replaces with the built
  image.
- **Images.** A container image is the built one, or one that machines-api
  copies from a registry the app's kind lists: `ghcr.io/holos-run/*` and
  `docker.io/onyxdotapp/*` for a preview, and also `docker.io/rustfs/*` and
  `docker.io/opensearchproject/*` for a layer app. The copy is by digest, at
  most 4096 MB. The stock CUDA model server is about 4.4 GB, so the fork builds
  a CPU one. The layer apps' nginx is built, so its base image is pulled by
  the build, not copied.
- **No files.** flyctl drops directory mounts, and machines-api refuses
  files. The nginx config is in its image. The PostgreSQL CA comes as the fly
  secret `DATABASE_CA_PEM`, or its older name `POSTGRES_CA_PEM`, and the
  Valkey CA as `REDIS_CA_PEM`. Onyx writes each CA to a file of mode 0600
  when it reads its configuration (`backend/onyx/configs/connection_urls.py`).
  The commands only check that the CAs are set.
- **Refused keys.** machines-api refuses `healthcheck`, `depends_on`, `user`,
  `secrets` and `env_from`. flyctl refuses `restart: unless-stopped`.
- **No interpolation, no `env_file`.** flyctl reads `environment` only as a
  map, and passes `${...}` to the container as written. The commands use
  `$VAR` on purpose: the container's shell expands it. These files are not
  for docker compose.
- **`command` is a list.** flyctl sends a string command as one argument.
- **127.0.0.1.** The containers share one network, and a Substrate container
  has no host aliases, so every upstream is `127.0.0.1`.
- **32 env entries a container**, counting fly.toml's `[env]`, which every
  container gets, and what machines-api adds. Secrets do not count: the init
  helper fetches them and sets them at boot.

## The env budget

Each container gets fly.toml's `[env]`, `FLY_PROCESS_GROUP`, `PRIMARY_REGION`
and, for a kind with a credential, `SSL_CERT_FILE` from machines-api. Both
kinds list the Anthropic credential.

| Container | `[env]` (standalone / preview) | flyctl | machines-api | Its own | Total, standalone | Total, preview |
| --- | --- | --- | --- | --- | --- | --- |
| `app` | 11 / 12 | 2 | 1 | 0 | 14 | 15 |
| `api` | 11 / 12 | 2 | 1 | 0 | 14 | 15 |
| `mcp` | 11 / 12 | 2 | 1 | 3 | 17 | 18 |
| `web` | 11 / 12 | 2 | 1 | 2 | 16 | 17 |
| `model` | - / 12 | 2 | 1 | 0 | - | 15 |

`[env]` holds 11 entries in `fly.standalone.toml` and 12 in
`fly.preview.toml`. The layer apps' kind, `onyx-data`, lists the Anthropic
credential too:

| App | Container | `[env]` | flyctl | machines-api | Its own | Total |
| --- | --- | --- | --- | --- | --- | --- |
| `<layer>-rustfs` | `app` | 0 | 2 | 1 | 0 | 3 |
| `<layer>-rustfs` | `rustfs` | 0 | 2 | 1 | 6 | 9 |
| `<layer>-opensearch` | `app` | 0 | 2 | 1 | 0 | 3 |
| `<layer>-opensearch` | `opensearch` | 0 | 2 | 1 | 3 | 6 |
| `<layer>-background` | `background` | 15 | 2 | 1 | 1 | 19 |
| `<layer>-background` | `indexing` | 15 | 2 | 1 | 1 | 19 |

Every container is under 32, so nothing moves to a file. The values that
differ for each app, and the credentials, are secrets, which the init helper
sets at boot outside that count:

| Secret | standalone | preview | What it is |
| --- | --- | --- | --- |
| `POSTGRES_HOST`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | yes | yes | The CNPG `-rw` Service, `<cluster>-rw.<ns>.svc.cluster.local`, and its user: the app user in a standalone preview, the layer's member role in a preview. The host must match the server certificate (`verify-full`). |
| `POSTGRES_CA_PEM` | yes | yes | The CNPG cluster's CA certificate, PEM. Onyx reads `DATABASE_CA_PEM` first, the name that machines-api's managed PostgreSQL attachment sets. |
| `DATABASE_URL`, `REDIS_URL` | optional | optional | In place of the split `POSTGRES_*` and `REDIS_*` settings, as machines-api's managed PostgreSQL and Valkey attachments set them. See [Data](#data). |
| `USER_AUTH_SECRET` | yes | yes | Signs Onyx's tokens; the api refuses to start without it. Shared by every preview of a layer. |
| `ENCRYPTION_KEY_SECRET` | optional | optional | Protects nothing today: the MIT edition ignores it. `onyx/utils/encryption.py` stores connector and provider secrets as plain text and logs a warning when a key is set. It takes effect only if the Enterprise backend comes back; then every preview of a layer must share it. |
| `WEB_DOMAIN` | yes | yes | `https://<app>.<apps domain>`. The preview's own kind writes it. |
| `REDIS_HOST`, `REDIS_PASSWORD` | no | yes | The layer's Valkey Service, `valkey.<layer>.svc.cluster.local`. The host must match the server certificate: Onyx checks it when it verifies against `REDIS_CA_PEM`. |
| `REDIS_CA_PEM` | no | yes | The CA of the layer's Valkey certificate, PEM. |
| `OPENSEARCH_HOST`, `OPENSEARCH_ADMIN_USERNAME`, `OPENSEARCH_ADMIN_PASSWORD` | no | yes | The layer's OpenSearch app at its set name, `set-<layer>-opensearch.machines-api.svc.cluster.local`, port 8082 (`OPENSEARCH_REST_API_PORT`), and the layer's member user, not `admin`. |
| `S3_ENDPOINT_URL`, `S3_AWS_ACCESS_KEY_ID`, `S3_AWS_SECRET_ACCESS_KEY` | no | yes | The layer's RustFS app at its set name, `http://set-<layer>-rustfs.machines-api.svc.cluster.local:8082`, and the key of the layer's member user, not the root key. |

In a standalone preview the kind writes its secrets into the app's own
Secret. In a preview, every one of them but `WEB_DOMAIN` comes from the layer:
machines-api adds the keys of the layer's `machines-api-set-secrets` to the
app's own at boot, the layer's winning over one of the same name, and `fly
secrets list` shows only the app's own.

**Every fly secret reaches every container**, including nginx and the web
image, which DanswerAI builds. machines-api gives each container all of the
app's secrets, as Fly does when a container names none, and the compose cannot
narrow that (`secrets` is refused). Trust the web image with the database
password, the encryption key and the rest, or do not deploy it.

## Data

- **PostgreSQL** by TLS passthrough, which only direct TLS reaches.
  `DATABASE_URL`, when set, gives the host, port, user, password, database
  and TLS settings; a part it does not give comes from `POSTGRES_*`. Its
  `sslmode`, `sslrootcert` and `sslnegotiation` are used as given. When
  neither the URL nor `POSTGRES_SSLMODE` gives a mode and the PostgreSQL CA
  is set, as for the URL that flyctl builds on `fly mpg create`, Onyx uses
  `verify-full`, the CA written to a file, and `sslnegotiation=direct`. A
  verifying mode with no `sslrootcert`, as in the URL of `fly mpg attach`,
  also uses that CA. libpq 17 (psycopg2-binary 2.9.11) gets `sslnegotiation`,
  and asyncpg gets `direct_tls` and an SSLContext with ALPN `postgresql`,
  which PostgreSQL 17 and later need for direct TLS. A URL with a verifying
  `sslmode` and no `sslnegotiation` is used as given, and Onyx logs a warning:
  a TLS passthrough gateway refuses it.
- **Valkey** by TLS passthrough. `REDIS_URL`, when set, gives the host,
  port, user, password and database number, and `rediss://` turns on TLS; a
  part it does not give comes from `REDIS_*`. Onyx sends a user other than
  `default`; for `default` it sends only the password. Onyx logs a warning
  when the URL's database is one that Celery uses (14 or 15). With TLS on and `REDIS_CA_PEM` set,
  Onyx verifies the server and its host name against that CA, written to a
  file named for the process's uid, unless `REDIS_SSL_CERT_REQS`, `REDIS_SSL_CA_CERTS` or
  `REDIS_SSL_CHECK_HOSTNAME` (or the same option in the URL) says otherwise.
  Without a URL, `REDIS_CA_PEM` alone turns on TLS. Onyx's redis pool and
  Celery's broker and result backend get these settings. Only `api` and
  `mcp` use Valkey in a preview; the model server does not, and the Celery
  workers run in the layer.
- **OpenSearch** at the layer app's set name over HTTP:
  `OPENSEARCH_USE_SSL=false`, port 8082, machines-api's app plane. The egress
  gateway adds the preview's actor JWT in `X-Holos-Actor`, which machines-api
  checks against the set and takes off; Onyx's own basic auth passes through.
- **RustFS** the same way, at `S3_ENDPOINT_URL`: `FILE_STORE_BACKEND=s3`. Onyx
  uses path-style addressing for an endpoint URL, and its SigV4 signature
  covers the Host with the port, which the layer's nginx passes on unchanged.
  The preview and the background set `AWS_REGION_NAME=us-east-1`, the region
  the layer's RustFS runs with (`RUSTFS_REGION`), so Onyx signs for the
  region RustFS serves and creates its bucket with no `LocationConstraint`.
- **Anthropic.** Set a placeholder key in Onyx's Anthropic provider. The egress
  gateway puts the real key in `x-api-key`. machines-api sets `SSL_CERT_FILE`
  to the gateway's trust bundle; `REQUESTS_CA_BUNDLE` points Python's
  `requests` at the same file.

## The layer apps

A persistence layer (kind `onyx-root`, made by the layer workflow) holds
one schema version's data: CloudNativePG and Valkey as pods in its namespace,
and three apps of kind `onyx-data`, each a member of the layer, made by the
workflow as `previews-worker`. Previews join the same layer.

| App | Files | Containers | Machine |
| --- | --- | --- | --- |
| `<layer>-rustfs` | `layer-rustfs/` | `app` (nginx, built) on `:80`, `rustfs` on `127.0.0.1:9000` | 1 CPU, 2 GB, `/data` mount of 1 GB |
| `<layer>-opensearch` | `layer-opensearch/` | `app` (nginx, built) on `:80`, `opensearch` on `127.0.0.1:9200` | 2 CPUs, 5 GB, data mount of 1 GB |
| `<layer>-background` | `compose.layer-background.yaml`, `fly.layer-background.toml` | `background` (built, supervisord with Celery and beat), `indexing` (model server) on `127.0.0.1:9000` | 2 CPUs, 6 GB, no mount |

**Reaching them.** A member of the layer reaches `<layer>-rustfs` and
`<layer>-opensearch` at their set names,
`set-<layer>-rustfs.machines-api.svc.cluster.local` and
`set-<layer>-opensearch.machines-api.svc.cluster.local`, port 8082, over HTTP.
The kind `onyx-data` serves its root's other members, so machines-api answers
those names, checks the member's actor JWT that the egress gateway adds, and
forwards to port 80 of the app. Nothing outside the layer reaches them: a
person's request to the app's own name goes through the platform's sign-in as
any app's does, and no member of another layer passes the JWT check.

**nginx.** RustFS and OpenSearch each have an nginx container named `app` on
port 80, where Substrate's router sends the app's traffic. OpenSearch will not
run as root, so it cannot bind port 80 itself. Each nginx is built by `fly
deploy` from the app's `Dockerfile`, with its `nginx.conf` in the image, since
no files can be written into a container, or deployed with `--image` from the
Holos images workflow's build of it. It runs as one process, streams
bodies of any size both ways, and passes the Host on unchanged, which RustFS
needs to verify a SigV4 signature. Building it also gives the deploy the image
of its own that `fly deploy` wants.

**RustFS.** The layer's S3 key is its root user: the command sets
`RUSTFS_ACCESS_KEY` and `RUSTFS_SECRET_KEY` from `S3_AWS_ACCESS_KEY_ID` and
`S3_AWS_SECRET_ACCESS_KEY` and hands over to the image's entrypoint. The
console is off. Onyx makes its bucket, `onyx-file-store-bucket`, the first time
`setup_onyx` runs, so the layer workflow's `setup_onyx` makes it. The wakeup
probe is RustFS's own `/health`.

**OpenSearch.** One node (`discovery.type=single-node`, so the bootstrap checks
do not apply), bound to `127.0.0.1`, a heap of 2 GB, no memory lock and no mmap
(`node.store.allow_mmap=false`, since `vm.max_map_count` cannot be raised in a
Machine). The security plugin stays on with basic auth and one user, `admin`,
until the background adds the members' user.
The demo configuration is not installed (`DISABLE_INSTALL_DEMO_CONFIG=true`),
since it adds users whose passwords are public, such as `readall`,
`kibanaserver` and `anomalyadmin`. Before each start the command writes
`internal_users.yml` with `admin` alone, hashed from `OPENSEARCH_ADMIN_PASSWORD`
by the plugin's own `hash.sh` through the environment, which the plugin loads
into its security index at the first start
(`plugins.security.allow_default_init_securityindex`); the index is on the
data mount after that. It also makes the transport layer's key and
certificate with the JDK's `keytool`, self-signed, for that boot: one node talks
to no other, on loopback. Checked locally against the image: `readall`,
`kibanaserver`, `anomalyadmin` and `admin:admin` get 401, `admin` with the
layer's password gets a green `_cluster/health`, and the security API lists
`admin` alone. TLS on HTTP is off (`plugins.security.ssl.http.enabled=false`),
since only nginx on loopback reaches it. The performance
analyzer, a second JVM, does not run. Only three of the image's 26 plugins
load: security, k-NN for Onyx's vector fields, and neural-search for its
hybrid query and `normalization-processor` search pipeline. The command removes
the others, about 1 GB, before each start. The wakeup probe, `/_holos/ready`, is
answered 200 by nginx once OpenSearch answers a request without credentials
with 401, so it waits for the security plugin. nginx does not log it, since
Substrate polls it every millisecond. A first boot takes under a minute on a
laptop, but several on marina's gVisor workers, where it is CPU-bound: with
every plugin it took over 4 minutes, and past 5 on a busy node. The check's
`grace_period`, 480s, is how long Substrate waits for the probe before it
crashes the actor.

**Background.** The Celery workers and beat run under Onyx's supervisord, as
upstream's `background` service runs them, less the Discord bot and Craft's
scheduled-task worker, and with two document-processing threads, to keep
within 6 GB (upstream's compose gives the background 10 GB). The `indexing`
container is the model server with `INDEXING_ONLY=True`, and serves both the
indexing and the inference model host. The background answers no requests, so
its toml has no `[http_service]` and no container is named `app`; nothing
wakes it, and the platform keeps it running while the layer has members
(a-layers-background-wakes-with-its-members). Its egress is
`api.anthropic.com`, with the key injected, and `holos.run`, the kind's
egress, by TLS passthrough, so the site's own certificate is verified against
the public roots in the trust bundle.

**Onyx's SSRF guard in the background.** Inside an actor every public name
resolves to a private address, so at Onyx's default SSRF Protection level
(`validate_all`) the web connector refuses every fetch. The background sets
`MCP_SERVER_ALLOW_PRIVATE_NETWORK=true`, which seeds the level
`allow_private_network`: admin-configured connectors may fetch, and fetches an
LLM starts are still validated. The egress gateway's allow list is the guard.
The level is one setting in the layer's database, and a level saved on the
admin page overrides the variable for the whole layer. A preview keeps the
default, since it fetches nothing from the web, and so its api refuses to make
a web connector for a public site: the background's setup adds the holos.run
connector (see [The layer's setup](#the-layers-setup)).

### The layer's setup

`python -m onyx.holos_layer_setup` runs at each start of the background, before
supervisord. Nothing else can do these steps: only the background reaches the
layer's PostgreSQL, and only previews run an api. Each step is idempotent. The
variables are in `fly.layer-background.toml`'s `[env]`, and the layer workflow
deploys with the same values. A step is off when its variables are unset.

1. `setup_onyx` for the default schema, and the file store's bucket.
2. With `HOLOS_LAYER_LLM_PROVIDER` (`anthropic`) and `HOLOS_LAYER_LLM_MODEL`
   (`claude-haiku-5-5`): one LLM provider named `Anthropic`, as the admin page
   makes it, with the API key `placeholder`. The egress gateway puts the real
   key in `x-api-key`; no real key is stored. The model is visible and is the
   default chat model. A provider that exists keeps its key; only the default
   is set again. The log says "The layer's LLM provider is set: anthropic
   claude-haiku-5-5."
3. With `HOLOS_LAYER_DOCS_URL` (`https://holos.run/docs/`): one web connector
   named `holos.run docs`, a recursive scrape of the URL, public, with its
   credential and pair. The layer has no users yet, so they have no owner, as
   Onyx's own default pair has none. One of that name that exists is left as
   it is. The beat starts its first index. The log says "The layer's web
   connector is set: https://holos.run/docs/."
4. With the `HOLOS_MEMBER_*` keys of the owner set secrets: the members'
   scoped credentials ([Secrets the layer gives its members](#secrets-the-layer-gives-its-members)).
   It waits up to 300 s for CloudNativePG to make the member role, grants it
   DML on the `public` schema and sets the default privileges for tables the
   owner makes later, then makes the RustFS user and the OpenSearch user with
   the owner's credentials through their admin APIs. The log says "The layer's
   members' credentials are scoped." Then it connects as `onyx_member` and
   creates a user, as a sign-up does, and always rolls it back. The log says
   "The layer's members can create a user: onyx_member." If the member cannot,
   the error says "A member of the layer (onyx_member) cannot create a user"
   and gives the database's reason. If previews keep `user` busy, the check
   is skipped with a warning ([What a member can do](#secrets-the-layer-gives-its-members)).
   A failure stops the setup, so the log
   never says it is done. Without the keys the step does nothing; with only
   some of them it fails.

   A layer of the kind `onyx-root-v2` runs on a managed Postgres (`fly mpg`),
   whose service makes the members' user, of the role `writer`, from its
   record's spec. Its background gets `DATABASE_URL` as the owner, `fly-user`,
   the members' URL as `HOLOS_MEMBER_DATABASE_URL`, and no
   `HOLOS_MEMBER_POSTGRES_*`, so this step makes no role and grants none. It
   runs the no-auth migration's function with the owner's rights, and takes
   back `CREATE` on the schema from `PUBLIC`, and from the `writer` role the
   writes to `alembic_version` and `search_settings` and `setval`, which the
   service's default privileges give it. The log says "The layer's members'
   PostgreSQL role is restricted: writer." The RustFS and OpenSearch users
   are made as above, and the sign-up check connects as the user of
   `HOLOS_MEMBER_DATABASE_URL`, `member`. A layer that sets both
   `DATABASE_URL` and `HOLOS_MEMBER_POSTGRES_*` fails.
5. Last, the log says "The persistence layer's setup is done."

The owner's credentials end with the setup. Before supervisord starts the
Celery workers and beat, the background's command puts the members' scoped
credentials in place of the owner's, and logs "The layer's background runs
with the members' credentials." On an `onyx-root-v2` layer the members'
PostgreSQL credentials are `HOLOS_MEMBER_DATABASE_URL`, which takes the place
of the owner's `DATABASE_URL`; without it the background stops before its
setup. The workers take tasks from the layer's Valkey, which every preview
can write to, so a preview can enqueue any task with any arguments. With the members' credentials, no task can do more than
the preview itself could. The registered tasks that delete or create
storage, and what they do on a layer:

| Task | What it would do | On a layer |
| --- | --- | --- |
| `run_old_index_reclaim_task`, `check_for_old_index_reclaim` | Drop an old index, named by a `search_settings` row | Members cannot write `search_settings`; the reclaim refuses a name that is not `danswer_chunk_[a-z0-9_]+`; `onyx_member` cannot delete an index; OpenSearch refuses a wildcard delete (`action.destructive_requires_name`). |
| `run_port_attempt_task`, `warm_index_before_swap_task`, `check_for_port` | Copy documents into a new index after a change of the search settings | No new search settings can be made, and `onyx_member` cannot create an index. |
| Connector deletion, pruning, `process_single_user_file_delete`, `cleanup_*` | Delete documents and their chunks, and user files' objects | Data in `danswer_chunk*` and `onyx-file-store-bucket`, which any preview may delete itself. |
| `monitor_opensearch_resources` | Read every index's stats | `_cat/indices` is refused to `onyx_member`; the task logs the error. |

No registered task takes a table, bucket or index name as an argument; tasks
that run DDL (`cloud_check_alembic`) or name schemas run only in a
multi-tenant deployment.

The workers cannot write `search_settings`, so they cannot finish an index
swap themselves. The setup swaps, as the owner, a new index that a migration
makes and that can serve at once. A migration whose new index needs a full
reindex before it swaps would never swap on a layer: build a new layer for
it.

At a preview's start, its `api` and `mcp` containers run
`python -m onyx.holos_layer_grant_wait`, which returns once the preview's user
may read `public.alembic_version`, at once for the owner or a standalone
preview's user. A member role has no privileges until the background grants
them, so a preview that boots first waits, up to
`HOLOS_LAYER_GRANT_WAIT_SECONDS` (900), and logs "Waiting for the layer's
background to grant this preview's user."

supervisord also runs `python -m onyx.holos_layer_watch`, the program
`holos_layer_watch`, which logs to the container's stdout. It polls the
database every 15 s. When the pair has a successful index attempt, it logs
"The layer's docs are indexed: <n> documents." once and exits 0. A failed
attempt logs "The layer's docs failed to index: <reason>." once, and the watch
continues, since Onyx tries again. Without `HOLOS_LAYER_DOCS_URL` it logs
nothing and exits 0. supervisord restarts it only on an unexpected exit. The
layer workflow matches these lines verbatim.

### Secrets the layer gives its members

The layer writes two set secrets, and machines-api adds the keys of one of them
to each member's secrets at boot, by the member's kind. Nobody sets them with
`fly secrets set`.

- `machines-api-set-owner-secrets` goes to a member whose kind says
  `sets.secrets: owner`: `onyx-data`, the layer's own apps.
- `machines-api-set-secrets` goes to every other member, a preview among them.
  It holds the members' scoped credentials.

| Secret | rustfs | opensearch | background | preview |
| --- | --- | --- | --- | --- |
| `POSTGRES_HOST`, `POSTGRES_DB`, `POSTGRES_CA_PEM` | - | - | yes | yes |
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | - | - | the owner, for the setup | `onyx_member` |
| `REDIS_HOST`, `REDIS_PASSWORD`, `REDIS_CA_PEM` | - | - | yes | yes |
| `S3_ENDPOINT_URL` | - | - | yes | yes |
| `S3_AWS_ACCESS_KEY_ID`, `S3_AWS_SECRET_ACCESS_KEY` | yes, its root user | - | the root user, for the setup | `onyx-member` |
| `OPENSEARCH_HOST` | - | - | yes | yes |
| `OPENSEARCH_ADMIN_USERNAME`, `OPENSEARCH_ADMIN_PASSWORD` | - | yes, its admin password | `admin`, for the setup | `onyx_member` |
| `USER_AUTH_SECRET` | - | - | yes | yes |
| `HOLOS_MEMBER_POSTGRES_USER`, `HOLOS_MEMBER_POSTGRES_PASSWORD`, `HOLOS_MEMBER_S3_ACCESS_KEY_ID`, `HOLOS_MEMBER_S3_SECRET_ACCESS_KEY`, `HOLOS_MEMBER_OPENSEARCH_USERNAME`, `HOLOS_MEMBER_OPENSEARCH_PASSWORD` | yes | yes | yes | - |

Every layer app gets all of the owner set secrets, as every container of a
Machine gets all of its app's secrets. The background makes the members' users
from the `HOLOS_MEMBER_*` keys, then runs its Celery workers as those users
([The layer's setup](#the-layers-setup)). It does that by setting
`POSTGRES_USER` and `POSTGRES_PASSWORD`, which the user and password of a
`DATABASE_URL` would override, so it refuses to start when both
`DATABASE_URL` and `HOLOS_MEMBER_POSTGRES_USER` are set.

**What a member can do.** The previews of a layer share its data by design, so
a member can still read and change all of it: other previews' uploads and
chats, and the documents in the indexes. It cannot change the layer itself:

- PostgreSQL: `onyx_member` has `SELECT`, `INSERT`, `UPDATE` and `DELETE` on
  the tables of `public`, and `USAGE` and `SELECT` on the sequences, so
  `nextval` but not `setval`. It owns nothing, so it cannot create, alter,
  drop or truncate a table. It only reads `alembic_version`, the layer's
  schema revision, and `search_settings`, which names the indexes the
  background makes and drops. Nobody but the owner can create in `public`. A
  preview runs no migrations. A preview's admin change of the search
  settings fails.
- RustFS: `onyx-member` can list the bucket `onyx-file-store-bucket` and get,
  put and delete its objects. Its policy denies `admin:*` and `sts:*`, so it
  cannot change its own key, make users or service accounts, or assume a
  role, and denies making, deleting and configuring buckets. RustFS answers
  its `ListBuckets` with the one bucket it may read, though the policy denies
  `s3:ListAllMyBuckets`.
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
- Valkey: the layer gives no user name, so every member uses Valkey's
  `default` user. Its ACL refuses `@admin` commands, `FLUSHALL`, `FLUSHDB`, `SWAPDB`,
  `KEYS`, `RESTORE`, `MIGRATE`, and `SCRIPT` and `FUNCTION` `FLUSH`, `KILL`,
  `DELETE` and `RESTORE`. Valkey checks every `DUMP` payload it reads
  (`sanitize-dump-payload yes`).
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

### Deploy the layer apps

The layer workflow runs these as `previews-worker`, in this order, once the
layer's record is ready and before any preview: RustFS and OpenSearch first,
since the background and `setup_onyx` use them. The background runs the layer's
one-time setup itself, before its workers start: `alembic upgrade head`, then
`python -m onyx.holos_layer_setup` ([The layer's setup](#the-layers-setup)).
Both are idempotent, so each start of the background runs them again. Deploy
previews once its log says "The persistence layer's setup is done." A serving
member deployed after a preview reaches that preview only at its next deploy.

```sh
fly apps create <layer>-rustfs --kind onyx-data --root <layer>
(cd deployment/fly/layer-rustfs && fly deploy -a <layer>-rustfs --ha=false)

fly apps create <layer>-opensearch --kind onyx-data --root <layer>
(cd deployment/fly/layer-opensearch && fly deploy -a <layer>-opensearch --ha=false)

fly apps create <layer>-background --kind onyx-data --root <layer>
(cd backend && fly deploy -a <layer>-background --ha=false \
  --config ../deployment/fly/fly.layer-background.toml)
```

The layer workflow deploys the same files with the Holos images workflow's
build of the layer's commit in place of a local build, and adds `--image` to
each `fly deploy`: `ghcr.io/holos-run/onyx-layer-rustfs-nginx`,
`ghcr.io/holos-run/onyx-layer-opensearch-nginx` and
`ghcr.io/holos-run/onyx-backend`, each tagged `sha-<commit>`. machines-api
copies each by digest; the backend is about 3.1 GB, under the 4096 MB limit.

One Machine each (`--ha=false`): RustFS and OpenSearch each hold their data on
their one Machine's mount, and a second background would run beat twice. The
OpenSearch image is about 2.9 GB, so its first copy can outlast the deploy's
60 s wait: deploy again when machines-api says it is still copying.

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

- Holos never builds or publishes it. machines-api copies it, by digest, into
  the customer's own Quay organization, as it copies any allowed image.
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

## Images of a pull request

The Holos PR images workflow (`.github/workflows/holos-pr-images.yml`) runs
when a pull request to `holos` is opened, reopened or gets a new head. It
builds two images from the head commit, not from the merge commit:

| Image | Built from | Use in a preview |
| --- | --- | --- |
| `ghcr.io/holos-run/onyx-app:sha-<head sha>` | `app/Dockerfile` | The `image` of the preview stack: its api and mcp. |
| `ghcr.io/holos-run/onyx-web:sha-<head sha>` | `web/Dockerfile` | The web server. By convention it has the same tag as `onyx-app`. |

- Each image has one tag, `sha-` and the full 40-character sha of the head.
  A tag is written once: the workflow does not build an image whose tag
  exists, such as on a re-run or on a `holos-*` branch, which the Holos images
  workflow builds too.
- The images of a head are ready when both tags exist. A controller sends a
  HEAD request for the manifest of each tag. When both return 200, it asks
  the Holos API for a preview stack. The HEAD request accepts the OCI image
  index media type, since the build pushes an index. A failed build leaves a
  tag missing, so the head never becomes ready.
- Both packages are public, so a cluster pulls them and a controller checks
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
- The switch has no effect until the pin of the preview's `app` (nginx) image
  moves to a build that has the script. See below.

**Sign-out.** Onyx's sign-out ends the Onyx session, then opens
`/auth/login`, which signs the person in again at once. To sign out, sign out
of the gate.

**Turn it on.** Set both variables for the app: in `fly.preview.toml`'s
`[env]`, where they are commented out, or as fly secrets that the preview's
kind writes. Each reaches every container, as [The env budget](#the-env-budget)
says; they add 2 entries to each container, well under 32. `AUTH_TYPE` stays
`basic`. The nginx image must be a build that has the script: move the pin of
`app` in `compose.preview.yaml` to an `onyx-nginx` build of a fork commit with
this patch. A preview needs no schema change and no migration.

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
- Move the `ghcr.io/holos-run/*` images in both compose files to the new
  branch, then pin them by digest once the workflow has published them.

A preview signs its user in on the first page load.
