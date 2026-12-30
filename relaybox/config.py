import json
import os
from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Endpoint:
    url: str
    secret: str


@dataclass(frozen=True)
class Settings:
    database_url: str
    endpoints: dict[str, Endpoint]
    api_token: str
    max_attempts: int = 5
    lease_seconds: int = 60

    @classmethod
    def from_env(cls):
        endpoints = {}
        for name, value in json.loads(os.environ["RELAY_ENDPOINTS"]).items():
            url = urlsplit(value["url"])
            if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.password or url.fragment:
                raise ValueError(f"Invalid URL for {name}")
            if not value["secret"]:
                raise ValueError(f"Empty signing secret for {name}")
            endpoints[name] = Endpoint(value["url"], value["secret"])
        token = os.environ["RELAY_API_TOKEN"]
        if not token:
            raise ValueError("RELAY_API_TOKEN is empty")
        return cls(os.environ["DATABASE_URL"], endpoints, token)
