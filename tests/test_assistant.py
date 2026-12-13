import json

import httpx
from conftest import act, create, login, state

from alliance.assistant import Intent
from alliance.chat import process_one


async def chat(db, text, operation=None, selections=None, callback=False):
    async with db.transaction() as tx:
        await tx.run(
            "INSERT INTO updates(payload) VALUES(?)",
            json.dumps(
                dict(
                    tg=11,
                    name="Owner",
                    text=text,
                    callback="button" if callback else None,
                )
            ),
        )

    async def fake(cfg, request):
        assert not callback
        assert "Player 11" not in str(request)
        if not operation:
            raise httpx.ReadTimeout("timeout")
        if text.startswith("Actually"):
            assert '"previous": {' in request["messages"][0]["content"]
        return Intent(operation=operation, selections=selections or []), 0.001

    assert await process_one(db, fake)
    async with db.transaction() as tx:
        return json.loads(
            (await tx.one("SELECT body FROM deliveries ORDER BY id DESC LIMIT 1"))[
                "body"
            ]
        )


async def test_assistant(api):
    db = api.db
    owner = await login(api, 11)
    a, b = await create(api, owner), await create(api, owner, 12)

    async def replies():
        return (await state(api, owner)).json()["replies"]

    async def press(n):
        return (await chat(db, f"confirm:{n}", callback=True))["text"]

    assert "specify" in (await chat(db, "Tuesday", "clarify"))["text"]
    first = await chat(
        db, "yes at ten", "reply", [dict(event=a, answer="yes", remark="late")]
    )
    assert "late" in first["text"] and first["buttons"] and not await replies()
    revised = await chat(db, "Actually 0.5", "reply", [dict(event=a, answer="limited")])
    assert "limited" in revised["text"] and "late" in revised["text"]
    assert await press(1) != "Saved." and not await replies()
    assert await press(2) == "Saved."
    assert await press(2) != "Saved."
    assert (await replies())[0]["version"] == 1
    assert (
        "1 attending (1 limited)"
        in (await chat(db, "who?", "attendance", [dict(event=a)]))["text"]
    )
    bulk = [dict(event=i, answer="no") for i in (b, a)]
    await chat(db, "both no", "reply", bulk)
    await act(api, owner, "reply", event=a, event_version=1, version=1, answer="yes")
    assert "Nothing saved" in await press(3)
    assert "expired" in await press(3)
    assert len(await replies()) == 1
    await chat(db, "both no", "reply", bulk)
    async with db.transaction() as tx:
        await tx.run("UPDATE proposals SET expires=0")
    assert await press(5) != "Saved."
    await chat(db, "both no", "reply", bulk)
    await chat(db, "/cancel")
    assert await press(6) != "Saved."
    await chat(db, "both no", "reply", bulk)
    assert await press(7) == "Saved."
    assert [r["answer"] for r in await replies()] == ["no", "no"]
    await chat(db, "cancel practice", "cancel", [dict(event=b)])
    assert await press(8) == "Saved."
    assert (await state(api, owner)).json()["events"][1]["cancelled"]
    assert "unavailable" in (await chat(db, "hello"))["text"]
    assert (await chat(db, "/events"))["buttons"]
