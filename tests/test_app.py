import base64
import http
from contextlib import contextmanager
from unittest import mock

import pytest
from kubernetes import client as k8s_client

from eoxhub_credentials_manager.config import Config
from eoxhub_credentials_manager.utils import B64DecodedAccessDict


@contextmanager
def do_mock_secret_list(secrets: list[k8s_client.V1Secret]):
    with mock.patch(
        "eoxhub_credentials_manager.app.k8s_client.CoreV1Api.list_namespaced_secret",
        return_value=k8s_client.V1SecretList(items=secrets),
    ) as mocker:
        yield mocker


@contextmanager
def do_mock_secret_read(secret: k8s_client.V1Secret):
    with mock.patch(
        "eoxhub_credentials_manager.app.k8s_client.CoreV1Api.read_namespaced_secret",
        return_value=secret,
    ) as mocker:
        yield mocker


@pytest.fixture()
def mock_secret_create():
    with mock.patch(
        "eoxhub_credentials_manager.app.k8s_client.CoreV1Api.create_namespaced_secret",
    ) as mocker:
        yield mocker


@pytest.fixture()
def mock_secret_patch():
    with mock.patch(
        "eoxhub_credentials_manager.app.k8s_client.CoreV1Api.patch_namespaced_secret",
    ) as mocker:
        yield mocker


@pytest.fixture()
def mock_secret_delete():
    with mock.patch(
        "eoxhub_credentials_manager.app.k8s_client.CoreV1Api.delete_namespaced_secret",
    ) as mocker:
        yield mocker


@pytest.fixture()
def mock_token_check():
    with mock.patch(
        "eoxhub_credentials_manager.utils.check_token", return_value=True
    ) as mocker:
        yield mocker


async def test_access_to_infrastructure_views_allowed_to_anyone(client):
    response = await client.get("/probe", headers={"X-Auth-Request-User": "other-user"})
    assert response.status_code == http.HTTPStatus.OK


async def test_credentials_show_no_results_initially(client, mock_token_check):
    with do_mock_secret_list(secrets=[]):
        response = await client.get("/")
    assert "no credentials" in response.text


async def test_credentials_are_shown(client, secret, mock_token_check):
    with do_mock_secret_list(secrets=[secret]):
        response = await client.get("/")

    # only show keys
    assert "username" in response.text
    assert "testington" not in response.text


async def test_only_labelled_credentials_are_shown(client, secret, mock_token_check):
    with do_mock_secret_list(secrets=[]) as mocker:
        await client.get("/")

    assert "edc-my-credentials" in mocker.mock_calls[0].kwargs["label_selector"]


async def test_edit_credentials_shows_contents(client, secret, mock_token_check):
    with do_mock_secret_read(secret):
        response = await client.get(f"/credentials-detail/{secret.metadata.name}")

    assert "username" in response.text
    assert B64DecodedAccessDict(secret.data)["username"] in response.text


def create_form_data(is_update: bool, with_spaces: bool = False):
    extra = "\t   " if with_spaces else ""
    return "&".join(
        [
            f"{k}={v}"
            for k, v in [
                ("secret_key", extra + "user" + extra),
                ("secret_key", "pw"),
                ("secret_value", "testington"),
                ("secret_value", "supersecret"),
            ]
            + ([] if is_update else [("credentials_name", extra + "new-secret" + extra)])
            + ([] if is_update else [("create", extra + "true" + extra)])
        ]
    )


async def test_edit_credentials_updates_secrets(client, mock_secret_patch, secret):
    with do_mock_secret_read(secret):
        response = await client.post(
            "/credentials-detail/existing-secret",
            content=create_form_data(is_update=True),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )

    body = mock_secret_patch.mock_calls[0].kwargs["body"]
    # update
    assert body["data"]["user"] == base64.b64encode(b"testington").decode()
    # delete old keys
    assert body["data"]["existing-key"] is None
    # new name
    assert body["metadata"]["name"] == "existing-secret"

    assert response.headers["location"] == ".."


async def test_create_credentials_creates_secrets(client, mock_secret_create, secret):
    with do_mock_secret_list(secrets=[secret]):
        response = await client.post(
            "/create/",
            content=create_form_data(is_update=False),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )

    kwargs = mock_secret_create.mock_calls[0].kwargs
    assert kwargs["body"].data["user"] == base64.b64encode(b"testington").decode()
    assert kwargs["body"].metadata.name == "new-secret"

    assert response.headers["location"] == ".."


# TODO: add tests for different types of secrets


async def test_delete_credentials_deletes_secrets(client, mock_secret_delete, secret):
    with do_mock_secret_read(secret):
        response = await client.delete(
            "/credentials-detail/foo",
        )
    assert response.status_code == http.HTTPStatus.NO_CONTENT

    assert mock_secret_delete.mock_calls[0].kwargs["name"] == "foo"


async def test_delete_credentials_not_allowed_for_other_secrets(
    client, mock_secret_delete, secret
):
    del secret.metadata.labels[Config().SECRETS_LABEL_KEY]

    with do_mock_secret_read(secret):
        response = await client.delete(
            "/credentials-detail/foo",
        )

    assert response.status_code == http.HTTPStatus.FORBIDDEN
    mock_secret_delete.assert_not_called()


async def test_create_credentials_trims_spaces(client, mock_secret_create, secret):
    with do_mock_secret_list(secrets=[secret]):
        await client.post(
            "/create/",
            content=create_form_data(is_update=False, with_spaces=True),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            follow_redirects=False,
        )

    kwargs = mock_secret_create.mock_calls[0].kwargs
    assert kwargs["body"].metadata.name == "new-secret"
    assert "user" in kwargs["body"].data
