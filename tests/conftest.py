import base64
from unittest import mock

import pytest
from httpx import ASGITransport, AsyncClient
from kubernetes import client as k8s_client

from eoxhub_credentials_manager.app import app
from eoxhub_credentials_manager.config import Config

USER = "foo-123"


@pytest.fixture
async def client():
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://testserver",
        headers={"X-Auth-Request-User": USER},
    ) as ac:
        yield ac


@pytest.fixture(autouse=True)
def mock_k8s_base():
    with (
        mock.patch("eoxhub_credentials_manager.app.k8s_config"),
        mock.patch(
            "eoxhub_credentials_manager.utils.current_namespace",
            return_value=USER,
        ),
    ):
        yield


@pytest.fixture()
def secret() -> k8s_client.V1Secret:
    data = {
        "username": "testington",
        "password": "123",
        "existing-key": "foo",
    }
    return k8s_client.V1Secret(
        metadata=k8s_client.V1ObjectMeta(
            name="credentials-a",
            labels={
                Config().SECRETS_LABEL_KEY: Config().SECRETS_LABEL_VALUE,
            },
        ),
        data={k: base64.b64encode(v.encode()) for k, v in data.items()},
    )
