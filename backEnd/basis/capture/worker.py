"""The capture worker: ``python -m basis.capture`` polls ``CAPTURE_TASK_QUEUE`` for the
``PropertyCaptureWorkflow`` and its activities, one activity at a time
(``max_concurrent_activities=1``: one browser per process; the lease in Postgres keeps it one
capture at a time across processes), and writes ``capture_state.worker_seen_at`` every 30
seconds, which ``GET /v1/ops/health`` reads. It needs the ``capture`` dependency group
(Playwright) and an installed Chromium; the API and the study worker need neither."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from temporalio.client import Client
from temporalio.worker import Worker

from basis.capture.activities import CaptureActivities
from basis.capture.governor import GovernorConfig
from basis.capture.health import WORKER_BEAT
from basis.capture.pg_store import PgCaptureStore
from basis.capture.runner import CaptureOptions, CaptureRunner, PinChecker
from basis.capture.workflow import PropertyCaptureWorkflow
from basis.config import Settings, load_settings
from basis.db.engine import create_engine
from basis.db.session import create_sessionmaker
from basis.geo import pin_check, pin_dwelling, pin_geocode, registry
from basis.geo.http import PoliteClient
from basis.obs.logging import configure_logging
from basis.pictures import Pictures
from basis.pictures.pg_store import pg_picture_sink
from basis.temporal.client import connect
from basis.worker.work_steps import Resolver, WorkStepInterceptor, pg_resolver

logger = logging.getLogger(__name__)


def pin_checker(settings: Settings) -> tuple[PinChecker | None, PoliteClient | None]:
    """The placement check over the public building footprints and address points
    (``CAPTURE_PIN_CHECK``, EVAL_REPORT 140) and the client it asks them with; nothing when
    the setting is ``off``."""
    if settings.capture_pin_check == "off":
        return None, None
    client = PoliteClient()
    # CAPTURE_PIN_PARCEL (EVAL_REPORT 174): the registry's parcel layers for the third record.
    parcels = list(registry.load()) if settings.capture_pin_parcel else None
    # CAPTURE_PIN_GEOCODER (EVAL_REPORT 177): the Census Geocoder's point, where to look again.
    geocoder = pin_geocode.census_geocoder(client) if settings.capture_pin_geocoder else None
    # CAPTURE_PIN_DWELLING (EVAL_REPORT 182): the dwelling among buildings carrying the address.
    dwelling = pin_dwelling.DEFAULT if settings.capture_pin_dwelling else None

    async def check(address: str | None, lat: float, lon: float) -> dict[str, Any]:
        return await pin_check.check_pin(
            client,
            address,
            (lon, lat),
            radius_m=pin_check.PIN_RADIUS_M,
            margin_m=pin_check.PIN_MARGIN_M,
            use_pin=pin_check.PIN_DECIDES,
            parcels=parcels,
            geocoder=geocoder,
            dwelling=dwelling,
        )

    return check, client


def build_capture_worker(
    client: Client,
    settings: Settings,
    store: PgCaptureStore,
    runner: Callable[..., CaptureRunner],
    *,
    resolve: Resolver | None = None,
) -> Worker:
    """``resolve``: the capture's study, firm and request for every attempt's log lines and
    step rows (:mod:`basis.worker.work_steps`, EVAL_REPORT 167); None binds the ids only."""
    activities = CaptureActivities(runner, store)
    return Worker(
        client,
        task_queue=settings.capture_task_queue,
        workflows=[PropertyCaptureWorkflow],
        activities=[activities.capture_property, activities.fail_capture],
        max_concurrent_activities=1,
        interceptors=[WorkStepInterceptor(resolve, store.record_step)],
    )


async def run_capture_worker(settings: Settings, stop: asyncio.Event) -> None:
    from basis.api.app import default_storage
    from basis.capture.playwright_browser import playwright_factory

    client = await connect(settings)
    engine = create_engine(settings)
    sessionmaker = create_sessionmaker(engine)
    store = PgCaptureStore(sessionmaker)
    storage, bucket = default_storage(settings)
    pictures = Pictures(storage, pg_picture_sink(sessionmaker), enabled=settings.step_pictures)
    holder = f"capture-{uuid.uuid4()}"
    config = GovernorConfig.of(settings)
    browser = playwright_factory(settings)
    options = CaptureOptions.of(settings)
    checker, geo_client = pin_checker(settings)

    def runner(heartbeat: Callable[[str], None]) -> CaptureRunner:
        return CaptureRunner(
            store,
            storage,
            bucket,
            browser,
            config=config,
            holder=holder,
            settle_s=settings.capture_settle_s,
            source_text=settings.capture_source_text,
            street_source_text=settings.capture_street_source_text,
            heartbeat=heartbeat,
            options=options,
            pin_checker=checker,
            pictures=pictures,
        )

    async def beat() -> None:
        while True:
            try:
                await store.worker_seen(datetime.now(UTC))
            except Exception:
                logger.warning("capture worker heartbeat failed", exc_info=True)
            await asyncio.sleep(WORKER_BEAT.total_seconds())

    resolve = pg_resolver(sessionmaker)
    worker = build_capture_worker(client, settings, store, runner, resolve=resolve)
    beating = asyncio.create_task(beat(), name="capture-worker-seen")
    polling = asyncio.create_task(worker.run())
    logger.info(
        "capture worker started",
        extra={"task_queue": settings.capture_task_queue, "holder": holder},
    )
    try:
        stopping = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait({polling, stopping}, return_when=asyncio.FIRST_COMPLETED)
        if polling in done:
            stopping.cancel()
            polling.result()
        else:
            await worker.shutdown()
            with contextlib.suppress(asyncio.CancelledError):
                await polling
    finally:
        beating.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beating
        await store.release_lease(holder)
        if geo_client is not None:
            await geo_client.aclose()
        await engine.dispose()
        logger.info("capture worker stopped")


def main(argv: Sequence[str] | None = None) -> None:
    argparse.ArgumentParser(prog="python -m basis.capture", description=__doc__).parse_args(argv)
    settings = load_settings()
    configure_logging(
        settings.log_level,
        json=settings.env != "dev",
        http_requests=settings.log_http_requests,
    )

    async def _run() -> None:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        await run_capture_worker(settings, stop)

    asyncio.run(_run())
