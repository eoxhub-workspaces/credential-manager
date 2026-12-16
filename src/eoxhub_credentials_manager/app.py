import base64
import http
import json
import logging
import os
from contextlib import asynccontextmanager
from typing import cast

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from kubernetes import client as k8s_client
from kubernetes import config as k8s_config
from kubernetes.client.exceptions import ApiException
from starlette_exporter import PrometheusMiddleware, handle_metrics

from eoxhub_credentials_manager.config import Config, CredentialsPayload
from eoxhub_credentials_manager.utils import (
    check_token,
    current_namespace,
    ensure_secret_is_mine,
    get_secret_list,
    mask_private_key,
    serialize_secret,
    update_env_var_annotations,
    validate_and_read_key,
)

# Configure the logger
logging.basicConfig(
    level="INFO", format="%(asctime)s - %(name)s - [%(levelname)s] - %(message).1000s"
)
logger = logging.getLogger(__name__)

templates = Jinja2Templates(directory="templates")


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        if os.getenv("KUBECONFIG"):
            k8s_config.load_kube_config(os.getenv("KUBECONFIG"))
        else:
            k8s_config.load_kube_config()
    except Exception:
        # load_kube_config might throw anything :/
        k8s_config.load_incluster_config()
    yield


app = FastAPI(title="EOxHub Credentials Manager", lifespan=lifespan)
app.add_middleware(PrometheusMiddleware)
app.add_route("/metrics", handle_metrics)


@app.get("/probe")
def probe():
    return {}


@app.get("/", response_class=HTMLResponse)
async def list_credentials(request: Request):
    """Load credentials manager overview page."""
    check_token(request)
    secrets_serialized = get_secret_list()
    return templates.TemplateResponse(
        request=request,
        name="credentials.html",
        context={
            "request": request,
            "secrets": secrets_serialized,
        },
    )


@app.get("/get-credentials")  # ?app=
async def list_credentials_api(request: Request, app=None):
    check_token(request)
    secret_list = get_secret_list()
    opaque_secrets = [s for s in secret_list if s.get("type") == "key-value (Opaque)"]
    if not app:
        return opaque_secrets
    return [s for s in opaque_secrets if s.get("annotations").get(f"eoxhub-env-{app}")]


@app.get("/create/", response_class=HTMLResponse)
async def create_form(request: Request):
    """Loads secret creation form."""
    return templates.TemplateResponse(
        request=request, name="create.html", context={"request": request}
    )


@app.post("/create/")
async def handle_create(request: Request, ssh_file: UploadFile = None):
    """Handles secret creation form submissions, validates SSH keys if required,
    and renders the appropriate credential template."""

    if not ssh_file:
        ssh_file = File(None)

    form_data = await request.form(max_files=0)
    secret_type = form_data.get("type")
    name = form_data.get("credentials_name")
    create = form_data.get("create")

    if name:
        current_secrets = [s.get("name") for s in get_secret_list()]
        secret_already_exists = name in current_secrets
        if secret_already_exists:
            return templates.TemplateResponse(
                request=request,
                name="create.html",
                context={
                    "request": request,
                    "secret_already_exists": True,
                    "credentials_name": name,
                    "selected_type": secret_type,
                },
            )

    if create:
        private_key_content = None
        if secret_type == "kubernetes.io/ssh-auth":
            if ssh_file.filename:
                logger.info("Validate provided ssh-file.")
                validate_private_key = await validate_and_read_key(ssh_file)
            else:
                logger.info("Validate provided privatekey.")
                private_key = (
                    str(form_data.get("privatekey", "")).rstrip("\n").replace("\r", "")
                    + "\n"
                )
                validate_private_key = await validate_and_read_key(private_key)

            if isinstance(validate_private_key, str):
                return templates.TemplateResponse(
                    request=request,
                    name="credential_ssh.html",
                    context={
                        "request": request,
                        "secret": {
                            "name": name,
                            "type": secret_type,
                            "data": {
                                "privatekey": form_data.get("privatekey", ""),
                            },
                        },
                        "is_new_credential": True,
                        "security_check_failed": validate_private_key,
                    },
                )
            private_key_content = validate_private_key.get("content")

        await create_or_update(request, private_key_content=private_key_content)

        return RedirectResponse(
            url="..",
            status_code=http.HTTPStatus.FOUND,
        )

    if secret_type == "kubernetes.io/ssh-auth":
        template = "credential_ssh.html"
    elif secret_type == "kubernetes.io/dockerconfigjson":
        template = "credential_dockerconfigjson.html"
    else:
        template = "credential_opaque.html"

    return templates.TemplateResponse(
        request=request,
        name=template,
        context={
            "request": request,
            "secret": {
                "name": name,
                "type": secret_type,
                "data": {},
            },
            "is_new_credential": True,
        },
    )


@app.get("/credentials-detail/{credential_name}", response_class=HTMLResponse)
async def credentials_detail(request: Request, credential_name: str = ""):
    check_token(request)
    is_new_credential = not bool(credential_name)

    if is_new_credential:
        secret_data = {"name": "", "data": {}}
    else:
        secret: k8s_client.V1Secret = k8s_client.CoreV1Api().read_namespaced_secret(
            name=credential_name,
            namespace=current_namespace(),
        )
        secret_data = serialize_secret(secret)

    secret_type = secret_data.get("type")
    data_map = cast(dict[str, str], secret_data.get("data", {}))  # necessary for mypy

    if secret_type == "kubernetes.io/ssh-auth":
        template = "credential_ssh.html"
        masked = mask_private_key(data_map.get("ssh-privatekey", ""))
        secret_data["data"] = {
            "ssh-privatekey": masked,
        }
    elif secret_type == "kubernetes.io/dockerconfigjson":
        template = "credential_dockerconfigjson.html"
        cfg = data_map.get(".dockerconfigjson", "")
        secret_data_dict = json.loads(cfg)

        registry = next(iter(secret_data_dict["auths"].keys()))
        username = secret_data_dict["auths"][registry].get("username", "")
        password = secret_data_dict["auths"][registry].get("password", "")
        auth = secret_data_dict["auths"][registry].get("auth", "")
        auth_decoded = base64.b64decode(auth.encode()).decode()
        secret_data["data"] = {
            "registry": registry,
            "username": username,
            "password": password,
            "auth": auth_decoded,
            ".dockerconfigjson": cfg,
        }
    else:
        template = "credential_opaque.html"

    if template:
        return templates.TemplateResponse(
            request=request,
            name=template,
            context={
                "request": request,
                "secret": secret_data,
                "is_new_credential": False,
            },
        )
    else:
        return RedirectResponse(
            url="..",
            status_code=http.HTTPStatus.NOT_FOUND,
        )


@app.post("/credentials-detail/{credentials_name}", response_class=HTMLResponse)
async def create_or_update(
    request: Request, credentials_name: str = "", private_key_content: str | None = None
):
    """Encodes form data based on secret type and creates or patches the corresponding
    Kubernetes Secret."""

    form_data = await request.form(max_files=0)

    is_update = bool(credentials_name)
    credentials_name = credentials_name or str(form_data.get("credentials_name")).strip()

    secret_type = form_data.get("type")
    secret_metadata = k8s_client.V1ObjectMeta(
        name=credentials_name,
        labels={Config().SECRETS_LABEL_KEY: Config().SECRETS_LABEL_VALUE},
    )
    secret_data = {}
    if secret_type == "kubernetes.io/ssh-auth":
        if isinstance(private_key_content, str):
            secret_data = {
                "ssh-privatekey": base64.b64encode(private_key_content.encode()).decode()
            }
    elif secret_type == "kubernetes.io/dockerconfigjson":
        registry = form_data.get("registry")
        username = form_data.get("username", "")
        password = form_data.get("password", "")
        auth = str(form_data.get("auth", ""))
        auth_encoded = base64.b64encode(auth.encode()).decode()

        dockercfg_dict = {
            "auths": {
                f"{registry}": {
                    "username": username,
                    "password": password,
                    "auth": auth_encoded,
                }
            }
        }
        dockercfg_json = json.dumps(dockercfg_dict)
        secret_data = {
            ".dockerconfigjson": base64.b64encode(dockercfg_json.encode()).decode()
        }
    else:
        secret_value = [str(sv) for sv in form_data.getlist("secret_value")]
        secret_key = [str(sk).strip() for sk in form_data.getlist("secret_key")]
        data = CredentialsPayload(
            credentials_name=credentials_name,
            secret_value=secret_value,
            secret_key=secret_key,
        )
        secret_data = {
            key: base64.b64encode(value.encode()).decode()
            for key, value in zip(data.secret_key, data.secret_value, strict=False)
        }

    new_secret = k8s_client.V1Secret(
        metadata=secret_metadata, data=secret_data, type=secret_type
    )

    if is_update:
        logger.info(f"Update secret '{credentials_name}'.")
        existing_secret = ensure_secret_is_mine(credentials_name)
        # set keys to None for deletion
        patch_body = new_secret.model_dump(exclude_none=True)
        patch_body["data"] = dict.fromkeys(existing_secret.data or {}) | (
            new_secret.data or {}
        )
        k8s_client.CoreV1Api().patch_namespaced_secret(
            name=credentials_name,
            namespace=current_namespace(),
            body=patch_body,
        )
        return RedirectResponse(
            url="..",
            status_code=http.HTTPStatus.FOUND,
        )
    else:
        try:
            logger.info(f"Create secret '{credentials_name}'.")
            k8s_client.CoreV1Api().create_namespaced_secret(
                namespace=current_namespace(),
                body=new_secret,
            )
        except ApiException as e:
            raise HTTPException(
                status_code=e.status,
                detail=f"Status {e.status} - {e.reason.title()}: "
                f"{json.loads(e.body).get('message')}",
            ) from e


@app.post("/credentials-detail/{credentials_name}/{app}")
async def add_credential_to_app_env(credentials_name: str, app: str):
    secret = ensure_secret_is_mine(credentials_name)
    secret = update_env_var_annotations(secret, f"eoxhub-env-{app}")
    k8s_client.CoreV1Api().patch_namespaced_secret(
        name=credentials_name,
        namespace=current_namespace(),
        body=secret,
    )
    logger.info(f"Secret '{credentials_name}' added to '{app}' as environment variable.")
    return Response(status_code=http.HTTPStatus.NO_CONTENT)


@app.delete("/credentials-detail/{credentials_name}")
async def delete_credentials(credentials_name: str):
    """Deletes Kubernetes Secret."""
    _ = ensure_secret_is_mine(credentials_name)
    k8s_client.CoreV1Api().delete_namespaced_secret(
        name=credentials_name,
        namespace=current_namespace(),
    )
    logger.info(f"Secret '{credentials_name}' deleted.")
    return Response(status_code=http.HTTPStatus.NO_CONTENT)
