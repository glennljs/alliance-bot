"""Publish committed team snapshots from the single Alliance server."""

import asyncio
import base64
import json
import logging
import random
from datetime import datetime, timedelta

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials
from requests import HTTPError

from .attendance import load_team
from .chat import access_stamp
from .core import digest
from .history import freeze_due
from .sheet_matrix import batch, matrix

log = logging.getLogger(__name__)
SCOPE = "https://www.googleapis.com/auth/spreadsheets"


class SheetSetupError(Exception):
    """Only static, operator-facing messages may be used here."""


def load_credentials(cfg):
    if cfg.google_service_account_base64:
        try:
            raw = base64.b64decode(
                cfg.google_service_account_base64.strip(), validate=True
            )
            info = json.loads(raw)
            if not isinstance(info, dict) or info.get("type") != "service_account":
                raise ValueError
            return Credentials.from_service_account_info(info, scopes=[SCOPE])
        except (TypeError, ValueError):
            raise SheetSetupError("Check GOOGLE_SERVICE_ACCOUNT_BASE64.") from None
    return Credentials.from_service_account_file(
        cfg.google_service_account_file, scopes=[SCOPE]
    )


def upload(cfg, rendered, timestamp, first):
    credentials = load_credentials(cfg)
    url = "https://sheets.googleapis.com/v4/spreadsheets/" + cfg.google_spreadsheet_id
    with AuthorizedSession(credentials) as session:
        response = session.get(
            url,
            params={
                "fields": "sheets(properties(sheetId,title,gridProperties),protectedRanges(range,warningOnly,requestingUserCanEdit,unprotectedRanges))"
            },
            timeout=15,
        )
        response.raise_for_status()
        tab = next(
            (
                s
                for s in response.json()["sheets"]
                if s["properties"]["sheetId"] == cfg.google_sheet_id
            ),
            None,
        )
        if not tab:
            raise SheetSetupError("Check the configured tab ID.")
        props = tab["properties"]
        if first:
            title = props["title"].replace("'", "''")
            response = session.get(
                url + "/values:batchGet",
                params={"ranges": f"'{title}'", "valueRenderOption": "FORMULA"},
                timeout=15,
            )
            response.raise_for_status()
            values = response.json()["valueRanges"][0].get("values", [])
            if values and (
                not values[-1] or not str(values[-1][0]).startswith("Last published\n")
            ):
                raise SheetSetupError("Choose an empty tab for initial setup.")
        requests = batch(
            cfg.google_sheet_id, rendered, timestamp, props["gridProperties"]
        )
        whole = {"sheetId": cfg.google_sheet_id}
        protections = [
            p
            for p in tab.get("protectedRanges", [])
            # Google omits zero-valued sheetId in a grid range on the first tab.
            if "range" in p
            and not (p["range"].keys() - {"sheetId"})
            and not p.get("warningOnly")
        ]
        if not protections:
            requests.append(
                {
                    "addProtectedRange": {
                        "protectedRange": {
                            "range": whole,
                            "description": "Alliance attendance",
                            "warningOnly": False,
                            "editors": {"users": [credentials.service_account_email]},
                        }
                    }
                }
            )
        elif not any(
            p.get("requestingUserCanEdit") and not p.get("unprotectedRanges")
            for p in protections
        ):
            raise SheetSetupError(
                "Allow the sync account to edit the entire protected tab."
            )
        response = session.post(
            url + ":batchUpdate", json={"requests": requests}, timeout=30
        )
        response.raise_for_status()


async def notify(tx, tg, text):
    body = dict(text=text, buttons=[], callback=None, access=await access_stamp(tx, tg))
    await tx.run("INSERT INTO deliveries(tg,body) VALUES(?,?)", tg, json.dumps(body))


async def record_result(db, state, destination, content_hash, timestamp, error):
    async with db.transaction() as tx:
        failures = state["failures"] + 1 if error else 0
        if error:
            message = f"Sheets sync failed ({error}). Retrying automatically. Last publish: {state['published_at'] or 'none'}."
            await tx.run("UPDATE sheet_sync SET failures=?", failures)
        else:
            message = f"Attendance published to Google Sheets at {timestamp}."
            await tx.run(
                """UPDATE sheet_sync SET published=?,destination=?,content_hash=?,
                            published_at=?,failures=0""",
                state["revision"],
                destination,
                content_hash,
                timestamp,
            )
        recipients = await tx.rows(
            """SELECT p.tg FROM sheet_requests r JOIN players p ON r.player=p.id
                                      WHERE r.revision<=? AND p.role='admin'""",
            state["revision"],
        )
        await tx.run("DELETE FROM sheet_requests WHERE revision<=?", state["revision"])
        targets = {row["tg"] for row in recipients}
        if failures == 5 or (not error and state["failures"] >= 5):
            targets.add(tx.cfg.owner_telegram_id)
        for tg in targets:
            await notify(tx, tg, message)
    return failures


async def publish_once(db):
    cfg = db.cfg
    destination = f"https://docs.google.com/spreadsheets/d/{cfg.google_spreadsheet_id}/edit#gid={cfg.google_sheet_id}"
    state = None
    content_hash = timestamp = error = None
    try:
        async with db.transaction() as tx:
            # Keep the committed revision for reporting if roster capture rolls back.
            state = await tx.one("SELECT * FROM sheet_sync")
            await freeze_due(tx)
            data = {}
            await load_team(tx, data)
            force = await tx.one("SELECT 1 FROM sheet_requests LIMIT 1")
            snapshot = await tx.one("SELECT * FROM sheet_sync")
        state = snapshot
        now = datetime.now(cfg.zone)
        rendered = matrix(data, now.strftime("%Y-%m-%dT%H:%M"), destination)
        content_hash = digest(json.dumps(rendered, sort_keys=True))
        first = state["destination"] != destination
        # Retry a failed forced refresh even when the local data is unchanged.
        if (
            not first
            and not force
            and not state["failures"]
            and content_hash == state["content_hash"]
        ):
            async with db.transaction() as tx:
                await tx.run("UPDATE sheet_sync SET published=?", state["revision"])
            log.debug("Sheets publish skipped: reason=unchanged")
            return 0

        # A timeout may mean Google applied the batch. Even a later revert must republish.
        async with db.transaction() as tx:
            await tx.run("UPDATE sheet_sync SET content_hash=NULL")
        timestamp = now.strftime("%d %b %Y %H:%M:%S %Z")
        log.debug(
            "Sheets upload started: first=%s forced=%s retry=%s",
            str(first).lower(),
            str(bool(force)).lower(),
            str(bool(state["failures"])).lower(),
        )
        await asyncio.to_thread(upload, cfg, rendered, timestamp, first)
    except HTTPError as exc:
        error = f"HTTP {exc.response.status_code}"
    except SheetSetupError as exc:
        error = str(exc)
    except Exception as exc:
        if state is None:
            raise
        error = type(exc).__name__
    if error:
        log.warning("Sheets publish failed (%s)", error)
    failures = await record_result(
        db, state, destination, content_hash, timestamp, error
    )
    log.debug(
        "Sheets publish recorded: outcome=%s failures=%d",
        "failed" if error else "published",
        failures,
    )
    return failures


async def next_refresh(db, started):
    # Use the time before publishing so a cutoff crossed during upload wakes us immediately.
    next_month = (started.replace(day=1) + timedelta(days=32)).replace(
        day=1, hour=0, minute=0, second=0, microsecond=0
    )
    async with db.transaction() as tx:
        row = await tx.one(
            """SELECT MIN(COALESCE(end, start)) AS cutoff FROM events
               WHERE cancelled=0 AND COALESCE(end, start)>?""",
            started.strftime("%Y-%m-%dT%H:%M"),
        )
    if row["cutoff"]:
        cutoff = datetime.fromisoformat(row["cutoff"]).replace(tzinfo=db.cfg.zone)
        return min(next_month, cutoff)
    return next_month


async def publisher(db):
    while True:
        try:
            db.sheet_changed.clear()
            started = datetime.now(db.cfg.zone)
            failures = await publish_once(db)
            if failures:
                delay = min(300, 2 ** min(failures, 9))
                await asyncio.sleep(random.uniform(delay / 2, delay))
                continue
            deadline = await next_refresh(db, started)
            now = datetime.now(db.cfg.zone)
            try:
                await asyncio.wait_for(
                    db.sheet_changed.wait(), deadline.timestamp() - now.timestamp()
                )
            except TimeoutError:
                pass
        except Exception as exc:
            log.error("Sheets worker error (%s)", type(exc).__name__)
            await asyncio.sleep(10)
