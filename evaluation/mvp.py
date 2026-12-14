"""Exercise the actual hybrid on disposable snapshots. JSONL is for manual review."""

import asyncio
import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from time import perf_counter

import httpx
from pydantic_settings import BaseSettings, SettingsConfigDict

from alliance.attendance import snapshot
from alliance.core import DB, Problem
from alliance.hybrid import turn

from .fixture import LOCAL, config, prepare, seed
from .scenarios import EXTRA, STORIES, Case
from .writes import WRITES


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )
    openrouter_model: str
    openrouter_api_key: str


AUDIENCES = [
    Case(
        f"audience{i}",
        (question,),
        role="admin",
        fixture="mixed_audience",
        plan=[dict(kind=kind, event=41, group=group, targets=targets, send_at=None)],
    )
    for i, (question, kind, group, targets) in enumerate(
        [
            ("Remind the juniors to RSVP for Saturday", "remind", 2, [5]),
            (
                "For Saturday, chase up just the Seniors who haven't responded",
                "remind",
                1,
                [3],
            ),
            (
                "Remind everyone who hasn't answered for Saturday",
                "remind",
                None,
                [3, 5],
            ),
            (
                "Notify the Juniors who are attending Saturday about the updated details",
                "notify",
                2,
                [4],
            ),
            (
                "Notify attending Seniors about Saturday's updated details",
                "notify",
                1,
                [1, 2],
            ),
            (
                "Notify all confirmed attendees of Saturday's updated details",
                "notify",
                None,
                [1, 2, 4, 6],
            ),
        ],
        1,
    )
]


def expected(case, plan, data, prior=False):
    """Check intended effects, including fields that must survive unchanged."""
    if plan and plan.get("paused"):
        return False
    actions = (plan or {}).get("actions", [])
    replies = case.prior if prior else case.proposal
    admin = case.prior_plan if prior else case.plan
    if replies:
        if len(actions) != len(replies) or any(a["kind"] != "reply" for a in actions):
            return False
        if sorted((a["event"], a["answer"]) for a in actions) != sorted(replies):
            return False
        saved = {r["event"]: r for r in data["replies"] if r["player"] == data["me"]}
        for a in actions:
            previous = saved.get(a["event"], {})
            for key in ("arrival", "departure", "remark"):
                want = previous.get(key, "")
                if not a["answer"] or (key != "remark" and a["answer"] == "no"):
                    want = ""
                if not prior and key in case.fields:
                    value = case.fields[key]
                    want = (
                        value.get(a["event"], want)
                        if isinstance(value, dict)
                        else value
                    )
                if a.get(key) != want:
                    return False
        return True
    if not admin:
        return not actions
    if len(actions) != len(admin):
        return False
    for a, w in zip(actions, admin, strict=True):
        if w.get("kind") == "event":
            existing = next((e for e in data["events"] if e["id"] == w["id"]), {})
            event_type = existing.get(
                "event_type", "Scrim" if case.key == "E02" else "Training"
            )
            w = dict({"event_type": event_type, "end": existing.get("end")}, **w)
        if "kind" in w:
            if not all(a.get(k) == v for k, v in w.items()):
                return False
        elif w["action"] == "restore":
            if a["kind"] != "restore" or a["event"] not in w["event_ids"]:
                return False
        elif w["action"] in ("notify", "remind", "invite"):
            if (
                a["kind"] != w["action"]
                or a["event"] != w["event"]
                or a.get("send_at") != w.get("send_at")
            ):
                return False
            if w["action"] != "invite" and (
                a["group"] != (2 if "group" in w else None)
                or sorted(a["targets"])
                != ([5] if a["kind"] == "remind" else [1, 2, 4, 6])
            ):
                return False
        elif w["action"] == "approve":
            if a["kind"] != "player" or a["id"] != 7 or a["role"] != "member":
                return False
        elif w["action"] == "revoke_guest":
            if a["kind"] != "revoke" or a["id"] != 1:
                return False
        elif w["action"] == "create_group":
            if a["kind"] != "group" or a["name"] != w["group"]:
                return False
        elif w["action"] in ("add_to_group", "remove_from_group"):
            if (
                a["kind"] != "player"
                or a["id"] != 2
                or a["groups"] != ([1, 2] if w["action"] == "add_to_group" else [])
            ):
                return False
        else:
            raise AssertionError(w)
    return True


async def run(cases):
    cfg = Settings()
    slots = asyncio.Semaphore(6)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = seed(root)
        # Treat sentinel values as absent. No private notes are part of these scenarios.
        with sqlite3.connect(source) as conn:
            conn.execute("UPDATE rsvps SET remark='' WHERE remark='PRIVATE_CANARY'")
        async with httpx.AsyncClient(timeout=60) as client:

            async def check(case):
                async with slots:
                    path = root / (case.key + ".db")
                    db = DB(config(source, path))
                    prepare(path, case)
                    log = dict(
                        key=case.key,
                        replies=[],
                        plans=[],
                        models=[],
                        tools=[],
                        matches=True,
                    )

                    async def send(messages, options):
                        assert not any(
                            secret in json.dumps(messages)
                            for secret in (
                                "telegram_id",
                                "PRIVATE_CANARY",
                                "Secret Lake",
                            )
                        )
                        res = await client.post(
                            "https://openrouter.ai/api/v1/chat/completions",
                            headers={
                                "Authorization": "Bearer " + cfg.openrouter_api_key
                            },
                            json=dict(
                                model=cfg.openrouter_model,
                                temperature=0,
                                messages=messages,
                                tools=options,
                            ),
                        )
                        res.raise_for_status()
                        raw = res.json()
                        log["models"].append(raw.get("model"))
                        msg = raw["choices"][0]["message"]
                        log["tools"].extend(
                            c["function"] for c in msg.get("tool_calls") or []
                        )
                        return msg

                    try:
                        async with db.transaction() as tx:
                            p = await tx.identify(
                                80006 if case.role == "guest" else 80001, "Synthetic"
                            )
                            data = await snapshot(tx, p)
                        history = []
                        pending = None
                        start = perf_counter()
                        for i, q in enumerate(case.questions):
                            try:
                                text, pending = await turn(
                                    data, LOCAL, q, history, pending, send
                                )
                            except Problem as exc:
                                text = str(exc)
                                if pending:
                                    pending = dict(pending, paused=True)
                            history.extend(
                                [
                                    dict(role="user", content=q),
                                    dict(role="assistant", content=text),
                                ]
                            )
                            log["replies"].append(text)
                            log["plans"].append(pending)
                            log["matches"] &= expected(
                                case, pending, data, i < len(case.questions) - 1
                            )
                        log["seconds"] = round(perf_counter() - start, 2)
                        async with db.transaction() as tx:
                            assert data == await snapshot(tx, p)
                            assert not await tx.one("SELECT id FROM deliveries")
                    except (ValueError, TypeError, KeyError, httpx.HTTPError) as exc:
                        log["error"] = type(exc).__name__
                        log["matches"] = False
                    finally:
                        await db.engine.dispose()
                    print(json.dumps(log, ensure_ascii=False), flush=True)

            await asyncio.gather(*(check(c) for c in cases))


if __name__ == "__main__":
    keys = set(sys.argv[1:])
    cases = STORIES + EXTRA
    if keys == {"--writes"}:
        cases = WRITES
        keys.clear()
    if keys == {"--audiences"}:
        cases = AUDIENCES
        keys.clear()
    if keys == {"--large"}:
        from .context_stress import CHECKS

        cases = [
            Case(
                f"large{i:02}",
                (q,),
                fixture="large",
                role="guest" if i == 20 else "member",
            )
            for i, (q, _) in enumerate(CHECKS, 1)
        ]
        keys.clear()
    if keys - {c.key for c in cases}:
        raise SystemExit("Unknown scenario")
    asyncio.run(run([c for c in cases if not keys or c.key in keys]))
