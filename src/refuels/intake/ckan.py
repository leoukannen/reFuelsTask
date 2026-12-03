"""data.gov.uk (CKAN) API access and file downloads, over plain HTTP with `requests`.

CKAN lists the dataset's CSV resources. CKAN's own `last_modified` field is empty for this
dataset, so change detection uses the file host's HTTP `Last-Modified` / `ETag` headers
(HEAD request), confirmed by a SHA-256 of the content after download.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from refuels import __version__
from refuels.config import CKAN_PACKAGE_SHOW_URL, DATASET_ID, HTTP_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Resource:
    id: str
    name: str
    url: str


@dataclass(frozen=True)
class RemoteVersion:
    last_modified: str | None
    etag: str | None


def http_session() -> requests.Session:
    session = requests.Session()
    retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504),
                  allowed_methods=("GET", "HEAD"))
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["User-Agent"] = f"refuels-pipeline/{__version__}"
    return session


def list_csv_resources(session: requests.Session) -> list[Resource]:
    resp = session.get(CKAN_PACKAGE_SHOW_URL, params={"id": DATASET_ID}, timeout=HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("success"):
        raise RuntimeError(f"CKAN package_show failed: {payload.get('error')}")
    resources = [
        Resource(id=r["id"], name=(r.get("name") or r["id"]).strip(), url=r["url"].strip())
        for r in payload["result"].get("resources", [])
        if (r.get("format") or "").strip().upper() == "CSV" and r.get("url")
    ]
    logger.info("CKAN lists %d CSV file(s) for dataset %s.", len(resources), DATASET_ID)
    return resources


def remote_version(session: requests.Session, resource: Resource) -> RemoteVersion:
    resp = session.head(resource.url, allow_redirects=True, timeout=HTTP_TIMEOUT_SECONDS)
    resp.raise_for_status()
    return RemoteVersion(resp.headers.get("Last-Modified"), resp.headers.get("ETag"))


def download(session: requests.Session, resource: Resource, dest: Path) -> str:
    """Streams the file to `dest`; returns its SHA-256."""
    digest = hashlib.sha256()
    with session.get(resource.url, stream=True, timeout=HTTP_TIMEOUT_SECONDS) as resp:
        resp.raise_for_status()
        with dest.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                fh.write(chunk)
                digest.update(chunk)
    return digest.hexdigest()
