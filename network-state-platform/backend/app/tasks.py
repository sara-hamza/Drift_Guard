"""Celery tasks. Registered on the shared celery_app when the worker imports this."""

from celery import chain

from app.services.drift_engine import run_drift_blocking
from app.services.netbox_sync import run_netbox_sync_blocking
from app.services.oxidized_reader import run_oxidized_sync_blocking
from app.services.parser_engine import run_parse_blocking
from app.worker import celery_app


@celery_app.task(name="nsmp.sync.netbox")
def sync_netbox_task() -> dict:
    """Full NetBox inventory sync into the local cache."""
    return run_netbox_sync_blocking()


@celery_app.task(name="nsmp.sync.oxidized")
def sync_oxidized_task() -> dict:
    """Mirror the Oxidized Git repo (latest configs + history) into the local cache."""
    return run_oxidized_sync_blocking()


@celery_app.task(name="nsmp.sync.parse")
def parse_task() -> dict:
    """Parse each device's latest raw config into canonical actual state."""
    return run_parse_blocking()


@celery_app.task(name="nsmp.sync.drift")
def drift_task() -> dict:
    """Diff intended vs actual canonical state and update drift_events."""
    return run_drift_blocking()


def build_pipeline_chain():
    """The full pipeline as an ordered Celery chain.

    Each stage consumes the previous stage's output, so they must never run
    concurrently. Defined once here and shared by both callers — celery-beat's
    scheduled run and `POST /sync {"type":"all"}` — so the two cannot drift apart.
    """
    return chain(sync_netbox_task.si(), sync_oxidized_task.si(), parse_task.si(), drift_task.si())


@celery_app.task(name="nsmp.sync.pipeline")
def pipeline_task() -> str:
    """Run the whole pipeline in dependency order. This is what celery-beat schedules."""
    return build_pipeline_chain().apply_async().id
