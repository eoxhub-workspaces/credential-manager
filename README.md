# EOxHub Credentials Manager

Small FastAPI CRUD application that allows users to manage their own Kubernetes Secrets within the current namespace.

Supported Kubernetes Secret types:
- **Key-Value (`Opaque`)** — displayed as `key-value (Opaque)`
- **SSH Auth (`kubernetes.io/ssh-auth`)** — private key upload or paste with validation and masking
- **Docker Config (`kubernetes.io/dockerconfigjson`)** — registry credentials (`registry`, `username`, `password`, `auth`)

# Frontend

- Existing Key-Value pairs are displayed.
- When adding a new Key-Value pair, the `Key` input is **validated** (alphanumeric, starting with a letter).
- The `Value` input type is dynamically set to `password` if the credential has a `cm_keyonly` annotation.
- If the credential has the `cm_readonly` or `cm_keyonly` annotations:
  - Both inputs (`Key` & `Value`) are set to **readonly**.
  - The credential **cannot be deleted**.
    
---

# Backend

## Structure

- `src/eoxhub_credentials_manager/app.py` — FastAPI application, lifespan Kubernetes client initialization, and route handlers.
- `src/eoxhub_credentials_manager/config.py` — Pydantic `Config` and `CredentialsPayload` models (loads `.env`).
- `src/eoxhub_credentials_manager/utils.py` — Secret helpers, SSH key validation/masking, namespace lookup, and OIDC/JWT token verification.

## App Setup & Middleware

```python
app = FastAPI(title="EOxHub Credentials Manager", lifespan=lifespan)
app.add_middleware(PrometheusMiddleware)
app.add_route("/metrics", handle_metrics)
```

* On startup (`lifespan`), the app loads the Kubernetes config from `KUBECONFIG` (if set), the default kubeconfig, or falls back to in-cluster config.
* `PrometheusMiddleware` collects request metrics and exposes them at `/metrics`.

## Configuration & Environment Variables

`Config` loads variables from `.env` using `python-dotenv`:

| Variable | Description |
| --- | --- |
| `SECRETS_LABEL_KEY` | Kubernetes label key used to scope secrets managed by this app. |
| `SECRETS_LABEL_VALUE` | Kubernetes label value required on managed secrets. |
| `KUBECONFIG` | Optional path to a kubeconfig file for local development. |
| `CREDENTIALS_NAMESPACE` | Optional target Kubernetes namespace. Falls back to `/var/run/secrets/kubernetes.io/serviceaccount/namespace`. |
| `CRED_ENV` | Set to `LOCAL` to skip OIDC/JWT token validation in `check_token()`. |
| `OIDC_ISSUER_URL` | Base issuer URL used to fetch `/.well-known/openid-configuration` for JWT verification (required when `CRED_ENV != "LOCAL"`). |

## Authentication

Protected endpoints call `check_token(request)` to validate `Authorization: Bearer <token>` headers using RS256 JWTs and the issuer's JWKS endpoint (cached with TTLs of 900s for JWKS client and 300s for token checks). Token checks are bypassed when `CRED_ENV=LOCAL`.

## Infrastructure Endpoints

* **`GET /probe`** — Health check endpoint returning `{}`.
* **`GET /metrics`** — Prometheus metrics endpoint.

## API & View Endpoints

### 1. List Credentials (Read All)

* **Path:** `GET /`
* **Function:** `list_credentials`
* **Auth:** `check_token`
* **Action:** Fetches all labeled secrets in the current namespace via `get_secret_list()` and renders `credentials.html`.

### 2. List Credentials API (Read)

* **Path:** `GET /get-credentials` (optional query parameter: `?app=<name>`)
* **Function:** `list_credentials_api`
* **Auth:** `check_token`
* **Action:** Returns serialized `key-value (Opaque)` secrets. If `app` is provided (e.g., `/get-credentials?app=jupyterlab`), filters to secrets annotated with `eoxhub-env-{app}`.

### 3. New Credential Form (Read / Create Flow)

* **Path:** `GET /create/`
* **Function:** `create_form`
* **Action:** Renders `create.html`.

### 4. Handle Credential Creation (Write)

* **Path:** `POST /create/`
* **Function:** `handle_create`
* **Action:**
  * Checks if a secret with the requested `credentials_name` already exists.
  * When `create` is submitted:
  * For `kubernetes.io/ssh-auth`, validates uploaded `ssh_file` or pasted `privatekey` via `validate_and_read_key()` (max 10KB, UTF-8, valid `BEGIN`/`END ... KEY` headers, extensions `.pem`, `.txt`, or none).
  * Delegates secret creation to `create_or_update()` and redirects to `..`.


* Otherwise renders the appropriate type-specific template (`credential_ssh.html`, `credential_dockerconfigjson.html`, or `credential_opaque.html`).



### 5. View Credential Detail (Read)

* **Path:** `GET /credentials-detail/{credential_name}`
* **Function:** `credentials_detail`
* **Auth:** `check_token`
* **Action:** Reads the secret from Kubernetes, serializes it, and renders the corresponding template:
  * `credential_ssh.html` (with `ssh-privatekey` masked via `mask_private_key()`).
  * `credential_dockerconfigjson.html` (with `.dockerconfigjson` parsed and `auth` base64-decoded).
  * `credential_opaque.html`.



### 6. Create or Update Credential (Write)

* **Path:** `POST /credentials-detail/{credentials_name}`
* **Function:** `create_or_update`
* **Action:**
  * Base64-encodes data based on secret type (`kubernetes.io/ssh-auth`, `kubernetes.io/dockerconfigjson`, or `Opaque` via `CredentialsPayload`).
* **Update:** Verifies ownership via `ensure_secret_is_mine()`, sets removed keys to `None` so Kubernetes deletes them, patches the secret, and redirects to `..`.
* **Create:** Calls `create_namespaced_secret()` and raises an `HTTPException` on Kubernetes `ApiException`.



### 7. Toggle App Environment Annotation (Write)

* **Path:** `POST /credentials-detail/{credentials_name}/{app}`
* **Function:** `add_credential_to_app_env`
* **Action:** Verifies ownership via `ensure_secret_is_mine()`, toggles the `eoxhub-env-{app}` annotation with `update_env_var_annotations()`, patches the secret, and returns `204 No Content`.

### 8. Delete Credential (Delete)

* **Path:** `DELETE /credentials-detail/{credentials_name}`
* **Function:** `delete_credentials`
* **Action:** Verifies ownership via `ensure_secret_is_mine()`, deletes the secret with `delete_namespaced_secret()`, and returns `204 No Content`.

---

# Local Development & Testing

## Option 1: Using `uv` (Recommended)

Install dependencies and create/sync the virtual environment:

```shell
uv sync
```

Run the development server:

```shell
uv run uvicorn eoxhub_credentials_manager.app:app --reload
```

*(Optionally, export `CRED_ENV=LOCAL`, `CREDENTIALS_NAMESPACE`, and `KUBECONFIG`—or place them in a `.env` file—when running against a local/dev cluster.)*

## Option 2: Using Docker

Build the image:

```shell
docker build -t eoxhub-credentials-manager .
```

Run the container with a `.env` file and your local kubeconfig mounted:

```shell
docker run --rm -p 8080:8080 \
  --env-file .env \
  -e KUBECONFIG=</path/to/kube/config> \
  -v "$HOME/.kube/config:/kube/config:ro" \
  eoxhub-credentials-manager
```

Or pass the environment variables directly:

```shell
docker run --rm -p 8080:8080 \
  -e CRED_ENV=LOCAL \
  -e CREDENTIALS_NAMESPACE=<your-namespace> \
  -e SECRETS_LABEL_KEY=<label-key> \
  -e SECRETS_LABEL_VALUE=<label-value> \
  -e KUBECONFIG=</path/to/kube/config> \
  -v "$HOME/.kube/config:/kube/config:ro" \
  eoxhub-credentials-manager
```
