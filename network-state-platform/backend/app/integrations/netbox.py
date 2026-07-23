"""NetBox client factory (intended-state source). Read-only usage."""

import logging
from typing import Any

import pynetbox
import requests
import urllib3

from app.core.config import settings

logger = logging.getLogger("nsmp.netbox")


class _TimeoutSession(requests.Session):
    """A requests session that applies a default timeout to every call.

    pynetbox exposes no timeout of its own — it delegates to this session, and
    requests' own default is to wait forever. An unresponsive NetBox would therefore
    pin a Celery worker indefinitely and the sync would neither finish nor fail.
    Subclassing (rather than wrapping `session.request`) keeps the override visible to
    type checkers and survives pynetbox calling the session in any way it likes.
    """

    def __init__(self, timeout: int) -> None:
        super().__init__()
        self._timeout = timeout

    def request(self, *args: Any, **kwargs: Any) -> requests.Response:
        kwargs.setdefault("timeout", self._timeout)
        return super().request(*args, **kwargs)


def get_netbox() -> pynetbox.api:
    """Return an authenticated pynetbox API client."""
    if not settings.netbox_token:
        raise RuntimeError("NETBOX_TOKEN is not configured")

    nb = pynetbox.api(settings.netbox_url, token=settings.netbox_token)
    session = _TimeoutSession(settings.netbox_timeout)
    session.verify = settings.netbox_verify_ssl
    nb.http_session = session

    if not settings.netbox_verify_ssl:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return nb
