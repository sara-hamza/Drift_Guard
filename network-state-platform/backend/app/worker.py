"""Celery application — the orchestration backbone.

In M1 the five domain services (netbox-sync, oxidized-reader, parser-engine,
drift-engine, compliance-engine) run as tasks in this worker. celery-beat
schedules periodic syncs. They can later be split into separate deployables
without code changes.
"""

from celery import Celery

from app.core.config import settings

celery_app = Celery(
    "nsmp",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)
celery_app.conf.update(
    task_track_started=True,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    timezone="UTC",
    beat_schedule={
        # One entry, not four. The stages form a dependency chain — NetBox builds the
        # inventory, Oxidized reads configs for those devices, the parser canonicalizes
        # them, drift compares the two sides — so scheduling them separately would fire
        # them simultaneously and let drift read a half-written parse. `nsmp.sync.pipeline`
        # chains them in order.
        "pipeline-hourly": {"task": "nsmp.sync.pipeline", "schedule": 3600.0},
    },
)


@celery_app.task(name="nsmp.ping")
def ping() -> str:
    """Trivial task to prove the worker is alive."""
    return "pong"


# Import tasks so they register on celery_app when the worker loads this module.
from app import tasks  # noqa: E402,F401
