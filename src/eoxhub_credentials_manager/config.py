import os

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv(".env")


class CredentialsPayload(BaseModel):
    credentials_name: str | None = ""
    secret_value: list[str]
    secret_key: list[str]


class Config(BaseModel):
    SECRETS_LABEL_KEY: str = os.getenv("SECRETS_LABEL_KEY")
    SECRETS_LABEL_VALUE: str = os.getenv("SECRETS_LABEL_VALUE")
    SECRETS_LABEL_VALUE_NEW: str = os.getenv("SECRETS_LABEL_VALUE_NEW")
