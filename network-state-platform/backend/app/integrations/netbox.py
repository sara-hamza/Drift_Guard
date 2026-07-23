"""NetBox client factory (intended-state source). Read-only usage."""

import logging

import pynetbox
import urllib3

from app.core.config import settings

logger = logging.getLogger("nsmp.netbox")


def get_netbox() -> pynetbox.api:
    """Return an authenticated pynetbox API client."""
    if not settings.netbox_token:
        raise RuntimeError("NETBOX_TOKEN is not configured")
    nb = pynetbox.api(settings.netbox_url, token=settings.netbox_token)
    nb.http_session.verify = settings.netbox_verify_ssl
    if not settings.netbox_verify_ssl:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    return nb
