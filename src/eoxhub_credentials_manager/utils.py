import base64
import collections
import http
import logging
import os
import re
from pathlib import Path

import cachetools
import jwt
import requests
from fastapi import HTTPException, Request, UploadFile
from kubernetes import client as k8s_client

from eoxhub_credentials_manager.config import Config

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)


# ---------------------------------------------------------------------------------------
# Secret handling
# ---------------------------------------------------------------------------------------
def ensure_secret_is_mine(credential_name: str) -> k8s_client.V1Secret:
    secret: k8s_client.V1Secret = k8s_client.CoreV1Api().read_namespaced_secret(
        name=credential_name,
        namespace=current_namespace(),
    )
    if (
        secret.metadata.labels.get(Config().SECRETS_LABEL_KEY)
        != Config().SECRETS_LABEL_VALUE
    ):
        raise HTTPException(status_code=http.HTTPStatus.FORBIDDEN)
    return secret


def serialize_secret(secret: k8s_client.V1Secret) -> dict:
    return {
        "name": secret.metadata.name,
        "data": B64DecodedAccessDict(secret.data),
        "annotations": secret.metadata.annotations or {},
        "type": secret.type if secret.type != "Opaque" else "key-value (Opaque)",
    }


def get_secret_list() -> list:
    secret_list: k8s_client.V1SecretList = k8s_client.CoreV1Api().list_namespaced_secret(
        namespace=current_namespace(),
        label_selector=f"{Config().SECRETS_LABEL_KEY}={Config().SECRETS_LABEL_VALUE}",
    )
    return [serialize_secret(secret) for secret in secret_list.items]


def update_env_var_annotations(secret, key):
    if isinstance(secret.metadata.annotations, dict):
        secret.metadata.annotations[key] = (
            None if secret.metadata.annotations.get(key) else "True"
        )
    else:
        secret.metadata.annotations = {key: "True"}
    logger.info(f"Add annotation '{key}: \"True\"' to '{secret}'.")
    return secret


# ---------------------------------------------------------------------------------------
# Utils
# ---------------------------------------------------------------------------------------
class B64DecodedAccessDict(collections.UserDict):
    def __getitem__(self, key) -> str:
        value = super().__getitem__(key)
        return base64.b64decode(value).decode()


def current_namespace():
    # getting the current namespace like this is documented, so it should be fine:
    # https://kubernetes.io/docs/tasks/access-application-cluster/access-cluster/
    if os.getenv("CREDENTIALS_NAMESPACE"):
        return os.getenv("CREDENTIALS_NAMESPACE")
    else:
        return Path.open("/var/run/secrets/kubernetes.io/serviceaccount/namespace").read()


async def validate_and_read_key(key: UploadFile | str):
    MAX_FILE_SIZE = 10 * 1024  # 10KB
    ALLOWED_EXTENSIONS = {".pem", ".txt", ""}  # Added empty string for no extension
    KEY_PATTERN = r"-----BEGIN (?P<type>.*?) KEY-----[\s\S]*?-----END (?P=type) KEY-----"

    if isinstance(key, str):
        content_bytes = key.encode()
    else:
        filename = str(key.filename).lower()
        ext = Path(filename).suffix.lower()

        if ext and ext not in ALLOWED_EXTENSIONS:
            return f"Unsupported file extension '{ext}'"

        content_bytes = await key.read(MAX_FILE_SIZE + 1)

    if len(content_bytes) > MAX_FILE_SIZE:
        return "Content exceeds the 10KB size limit."

    try:
        text_content = content_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return "Content is not valid UTF-8 text."

    match = re.search(KEY_PATTERN, text_content)
    if not match:
        return "Valid Key headers (BEGIN/END) not found."

    return {
        "status": "success",
        "key_type": match.group("type"),
        "content": text_content,
    }


def mask_private_key(key):
    def mask_depending_on_length(part, beginning=True):
        if len(part) < 20:
            return "***"
        else:
            if beginning:
                return f"{part[:4]}{'*' * (len(part) - 4)}"
            else:
                return f"{'*' * (len(part) - 4)}{part[-4:]}"

    KEY_PATTERN = (
        r"-----BEGIN (?P<type>.*?) KEY-----"
        r"\s*(?P<body>[\s\S]*?)\s*-----END (?P=type) KEY-----"
    )
    match = re.search(KEY_PATTERN, key)
    content = match.group("body")
    rows = content.split("\n")
    for idx, row in enumerate(rows):
        if idx == 0:
            rows[idx] = mask_depending_on_length(rows[idx])
        elif row == rows[-1]:
            rows[idx] = mask_depending_on_length(rows[idx], False)
            break
        else:
            rows[idx] = f"{'*' * len(row)}"
    masked = "\n".join(rows)
    return key.replace(content, masked)


# ---------------------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------------------
def check_token(request: Request):
    token = request.headers.get("authorization", "").replace("Bearer ", "")
    if os.getenv("CRED_ENV") != "LOCAL":
        logger.debug("Checking token")
        check_token_content(token)


@cachetools.cached(cache=cachetools.TTLCache(maxsize=1, ttl=900))
def get_jwks_client():
    well_known_url = f"{os.getenv('OIDC_ISSUER_URL')}/.well-known/openid-configuration"
    logger.debug(f"{well_known_url=}")
    jwks_uri = requests.get(well_known_url).json()["jwks_uri"]
    return jwt.PyJWKClient(jwks_uri)


@cachetools.cached(cache=cachetools.TTLCache(maxsize=1, ttl=300))
def check_token_content(token):
    jwks_client = get_jwks_client()
    if not token:
        logger.warning("Token missing")
        raise HTTPException(status_code=401, detail="Token missing")
    try:
        signing_key = jwks_client.get_signing_key_from_jwt(token)
        try:
            jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience="account",
                options={"verify_exp": True},
            )
        except jwt.MissingRequiredClaimError as e:
            logger.warning(f"{e}\n{token=}")
            data = jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                options={"verify_exp": True},
            )
            logger.warning(f"{data=}")
    except jwt.ExpiredSignatureError as e:
        logger.info("Token has expired")
        raise HTTPException(status_code=401, detail="Token has expired") from e
    except jwt.InvalidTokenError as e:
        logger.info(f"Invalid token: {e}")
        raise HTTPException(status_code=401, detail=f"Invalid token: {e}") from e
    logger.debug("Token valid")
