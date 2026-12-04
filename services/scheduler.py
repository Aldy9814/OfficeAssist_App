import asyncio
import logging
import os
from typing import Optional

from services import delivery_log
from services.broadcast_service import run_due
from services.settings import is_bot_enabled
from services.wa_client import get_client

log = logging.getLogger("broadcast.scheduler")

async def run_broadcast_scheduler(interval: Optional[int] = None) -> None:
    interval = interval or int(os.getenv("BROADCAST_INTERVAL_SECONDS", "30"))
    client = get_client()
    log.info("Broadcast scheduler dimulai (provider=%s, interval=%ss)", type(client).__name__, interval)
    await asyncio.to_thread(delivery_log.ensure_table)
    while True:
        try:
            if not await asyncio.to_thread(is_bot_enabled):
                await asyncio.sleep(interval)
                continue
            results = await asyncio.to_thread(run_due, client, False)
            for r in results:
                log.info(
                    "Broadcast #%s: ok=%s failed=%s status=%s notes=%s",
                    r.get("id"),
                    r.get("ok"),
                    r.get("failed"),
                    r.get("status_after"),
                    r.get("notes")
                )
                for rec in r.get("recipients", []):
                    res = str(rec.get("result", ""))
                    if res.startswith(("failed", "skipped")):
                        log.warning("Broadcast #%s -> %s (%s): %s", r.get("id"), rec.get("name"), rec.get("phone"), res)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Broadcast scheduler error")
        await asyncio.sleep(interval)