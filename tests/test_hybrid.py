import asyncio
import json
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import InputRichMessage
from conftest import act, create, login, state, submitted_registration

from alliance import hybrid
from alliance.chat import deliver_message, deliver_one, process_one


@pytest.fixture
async def chat(api, monkeypatch):
    owner = await login(api, 11)
    event = await create(api, owner)

    async def complete(cfg, messages, options):
        # Model I/O must not hold a SQLite transaction.
        async with api.db.transaction() as tx:
            assert await tx.one("SELECT id FROM events")
        question = messages[-1]["content"]
        if question == "unsure":
            return {"content": "Which time?"}
        if question == "fail":
            raise TimeoutError
        if question.startswith("confirm:") or question == "Confirm":
            return dict(
                tool_calls=[dict(function=dict(name="review_draft", arguments="{}"))]
            )
        if question == "race":
            await act(api, owner, "cancel", event=event, version=1)
        items = [dict(entry=1, answer="no")]
        if question.startswith("RSVP Tuesday 1 Jan 2030 10am Training 0.5"):
            items = [dict(entry=1, answer="limited")]
            if " - " in question:
                items[0].update(
                    timing="arrival", arrival="11:00", remark="reaching late at 11am"
                )
        if question == "invalid":
            items.append(dict(entry=99, answer="yes"))
        fn = dict(name="draft_rsvps", arguments=json.dumps(dict(items=items)))
        return dict(tool_calls=[dict(id="1", function=fn)])

    monkeypatch.setattr(hybrid, "complete", complete)

    async def send(text, button=False, tg=11, *, bot=None):
        async with api.db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(payload) VALUES(?)",
                json.dumps(
                    dict(
                        tg=tg,
                        name=f"Player {tg}",
                        text=text,
                        callback="cb" if button else None,
                    )
                ),
            )
        assert await process_one(api.db, bot)
        async with api.db.transaction() as tx:
            return json.loads(
                (await tx.one("SELECT body FROM deliveries ORDER BY id DESC LIMIT 1"))[
                    "body"
                ]
            )

    return owner, event, send


@pytest.mark.parametrize("typing_fails", [False, True])
async def test_typing_during_model_reply(chat, monkeypatch, typing_fails):
    _, _, send = chat
    typing_started = asyncio.Event()
    typing_task = None

    async def send_chat_action(**kwargs):
        nonlocal typing_task
        typing_task = asyncio.current_task()
        typing_started.set()
        if typing_fails:
            raise TelegramNetworkError(method=None, message="Network unavailable")
        await asyncio.Future()

    async def complete(cfg, messages, options):
        await asyncio.wait_for(typing_started.wait(), timeout=1)
        return {"content": "Here’s your answer."}

    bot = AsyncMock()
    bot.send_chat_action.side_effect = send_chat_action
    monkeypatch.setattr(hybrid, "complete", complete)

    await send("/events", bot=bot)
    bot.send_chat_action.assert_not_awaited()

    reply = await send("When is training?", bot=bot)
    assert reply["text"] == "Here’s your answer."
    bot.send_chat_action.assert_awaited_once_with(chat_id=11, action="typing")
    assert typing_task is not None and typing_task.done()


async def test_plain_text_rsvp_from_event_details(api, chat):
    owner, event, send = chat
    detail = await send(f"show:{event}", True)
    example = detail["text"].splitlines()[-1]
    request = example.split(" - ")[0]
    invalid = await send(request)
    assert "needs a remark" in invalid["text"]
    assert not invalid["buttons"]
    await send(f"/rsvp {event}.1.0 0.5 11:00 - reaching late at 11am")
    assert not (await state(api, owner)).json()["replies"]

    draft = await send(request + " - reaching late at 11am")
    assert "Limited (0.5)" in draft["text"] and "reaching late at 11am" in draft["text"]
    assert not (await state(api, owner)).json()["replies"]
    confirm = draft["buttons"][0][0][1]
    assert "is set to Limited (0.5)" in (await send(confirm, True))["text"]
    rsvp = (await state(api, owner)).json()["replies"][0]
    assert (rsvp["answer"], rsvp["arrival"], rsvp["remark"]) == (
        "limited",
        "11:00",
        "reaching late at 11am",
    )


async def test_plain_text_event_description_draft(api, chat, monkeypatch):
    owner, _, send = chat
    request = "Training on thursday at 7pm at CCAB, bring shoes"
    start = "2030-01-03T19:00"

    async def complete(cfg, messages, options):
        question = messages[-1]["content"]
        calendar = json.loads(messages[1]["content"].split("\n", 1)[1])["calendar"]
        if question == request:
            tool = "draft_new_events"
            item = dict(start=start, location="CCAB", description="bring shoes")
        else:
            assert question == "Clear the description for Thursday's training"
            event = next(e for e in calendar if e["start"] == start)
            assert event["description"] == "bring shoes"
            tool = "draft_event_edits"
            item = dict(entry=event["entry"], description="")
        schema = next(
            o["function"]["parameters"]
            for o in options
            if o["function"]["name"] == tool
        )
        assert "description" in schema["properties"]["items"]["items"]["properties"]
        fn = dict(name=tool, arguments=json.dumps(dict(items=[item])))
        return dict(tool_calls=[dict(id="1", function=fn)])

    async def events():
        return (await state(api, owner)).json()["events"]

    monkeypatch.setattr(hybrid, "complete", complete)
    draft = await send(request)
    assert "Thursday 3 Jan 7pm · CCAB" in draft["text"]
    assert "Description · bring shoes" in draft["text"]
    assert all(e["start"] != start for e in await events())
    await send(draft["buttons"][0][0][1], True)

    event = next(e for e in await events() if e["start"] == start)
    assert (event["location"], event["description"]) == ("CCAB", "bring shoes")
    view = await send(f"show:{event['id']}", True)
    assert "\n\nbring shoes\n\n" in view["text"]

    draft = await send("Clear the description for Thursday's training")
    assert "Description · bring shoes → unset" in draft["text"]
    assert next(e for e in await events() if e["id"] == event["id"])["description"]
    await send(draft["buttons"][0][0][1], True)
    assert (
        next(e for e in await events() if e["id"] == event["id"])["description"] == ""
    )


async def test_venue_revision_retires_only_delivered_draft(api, chat, monkeypatch):
    owner, _, send = chat
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 101

    async def complete(cfg, messages, options):
        item = dict(start="2030-01-03T19:00", location=messages[-1]["content"])
        fn = dict(name="draft_new_events", arguments=json.dumps(dict(items=[item])))
        return dict(tool_calls=[dict(id="1", function=fn)])

    monkeypatch.setattr(hybrid, "complete", complete)
    await send("Ling Zhen's house")
    assert await deliver_one(api.db, bot)
    await send("LZ's house")
    latest = await send("LZ and Denise's house")
    assert await deliver_one(api.db, bot)  # Skip undelivered intermediate version.
    bot.delete_message.assert_not_awaited()
    bot.send_message.side_effect = TelegramNetworkError(method=None, message="offline")
    assert await deliver_one(api.db, bot)
    bot.delete_message.assert_not_awaited()
    async with api.db.transaction() as tx:
        await tx.run("UPDATE deliveries SET due=0")
    bot.send_message.side_effect = None
    bot.send_message.return_value.message_id = 103
    assert await deliver_one(api.db, bot)
    assert "LZ and Denise's house" in bot.send_message.await_args.args[1]
    bot.delete_message.assert_awaited_once_with(chat_id=11, message_id=101)
    await send(latest["buttons"][0][0][1], True)
    events = (await state(api, owner)).json()["events"]
    assert any(e["location"] == "LZ and Denise's house" for e in events)


async def test_correction_during_telegram_send(api, chat):
    _, _, send = chat
    bot = AsyncMock()

    async def correct_while_sending(*args, **kwargs):
        await send("Confirm")
        return bot.send_message.return_value

    bot.send_message.return_value.message_id = 101
    bot.send_message.side_effect = correct_while_sending
    await send("no")
    assert await deliver_one(api.db, bot)
    bot.send_message.side_effect = None
    bot.send_message.return_value.message_id = 102
    assert await deliver_one(api.db, bot)
    bot.delete_message.assert_awaited_once_with(chat_id=11, message_id=101)


@pytest.mark.parametrize("change", ["message", "series", "removed"])
async def test_skip_cleanup_if_draft_changed_during_send(api, chat, change):
    _, _, send = chat
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 101
    await send("no")
    assert await deliver_one(api.db, bot)

    async def replace_during_send(*args, **kwargs):
        async with api.db.transaction() as tx:
            if change == "message":
                await tx.run("UPDATE recent SET draft_message=103")
            elif change == "series":
                await tx.run(
                    "UPDATE recent SET context=json_set(context,'$.draft_series','other')"
                )
            else:
                await tx.run("DELETE FROM recent")
        return bot.send_message.return_value

    await send("Confirm")
    bot.send_message.return_value.message_id = 102
    bot.send_message.side_effect = replace_during_send
    assert await deliver_one(api.db, bot)
    bot.delete_message.assert_not_awaited()
    bot.edit_message_text.assert_not_awaited()
    async with api.db.transaction() as tx:
        row = await tx.one("SELECT draft_message FROM recent")
        if change == "removed":
            assert row is None
        else:
            assert row["draft_message"] == (103 if change == "message" else 101)


@pytest.mark.parametrize("edit_fails", [True, False])
async def test_draft_cleanup_is_best_effort(api, chat, edit_fails):
    _, _, send = chat
    bot = AsyncMock()
    bot.send_message.return_value.message_id = 101
    await send("no")
    assert await deliver_one(api.db, bot)
    bot.delete_message.side_effect = TelegramBadRequest(
        method=None, message="can't delete"
    )
    if edit_fails:
        bot.edit_message_text.side_effect = TelegramNetworkError(
            method=None, message="offline"
        )
    bot.send_message.return_value.message_id = 102
    latest = await send("Confirm")
    assert await deliver_one(api.db, bot)
    edit = bot.edit_message_text.await_args.kwargs
    assert edit["message_id"] == 101 and edit["reply_markup"] is None
    assert "replaced" in edit["text"]
    assert not await deliver_one(api.db, bot)
    assert "is set to No" in (await send(latest["buttons"][0][0][1], True))["text"]


async def test_only_latest_button_can_save_once(api, chat):
    owner, event, send = chat
    draft = await send("no")
    old = draft["buttons"][0][0][1]
    await send(old)
    review = await send("Confirm")
    assert review["text"] == draft["text"]
    assert review["text"].endswith("Tap Confirm to go ahead.")
    current = review["buttons"][0][0][1]
    assert current != old
    assert "expired" in (await send(old, True))["text"]
    invite = await act(api, owner, "invite", event=event, version=1)
    guest = await login(api, 22)
    assert (await act(api, guest, "redeem", code=invite.json()["code"])).is_success
    current = (await send("no"))["buttons"][0][0][1]
    assert "expired" in (await send(current, True, 22))["text"]
    assert not (await state(api, owner)).json()["replies"]
    assert (await send(current, True))["text"] == (
        "Your RSVP for Training on Tuesday 1 Jan 10am is set to No."
    )
    assert "expired" in (await send(current, True))["text"]
    replies = (await state(api, owner)).json()["replies"]
    assert [(r["answer"], r["version"]) for r in replies] == [("no", 1)]


@pytest.mark.parametrize("reason", ["expiry", "discard", "stale"])
async def test_invalidated_draft(api, chat, reason):
    owner, event, send = chat
    confirm, discard = (await send("no"))["buttons"][0]
    if reason == "discard":
        assert "discarded" in (await send(discard[1], True))["text"]
    elif reason == "expiry":
        async with api.db.transaction() as tx:
            await tx.run("UPDATE recent SET expires=0")
    else:
        assert (await act(api, owner, "cancel", event=event, version=1)).is_success
        bot = AsyncMock()
        assert await deliver_one(api.db, bot)
        assert "Team details changed" in str(bot.send_message.await_args)
        assert "Park" not in str(bot.send_message.await_args)
    assert "expired" in (await send(confirm[1], True))["text"]
    assert not (await state(api, owner)).json()["replies"]


async def test_fail_closed(api, chat):
    owner, _, send = chat
    assert "/events" in (await send("fail"))["text"]
    assert not (await send("invalid"))["buttons"]
    assert "changed" in (await send("race"))["text"]
    assert not (await state(api, owner)).json()["replies"]


@pytest.mark.parametrize("scenario", ["empty", "submitted", "member"])
async def test_read_registration_requests_in_chat(api, chat, monkeypatch, scenario):
    _, _, send = chat
    await login(api, 22)
    await login(api, 33)
    if scenario != "empty":
        await submitted_registration(api, 33, "Applicant Name")
    if scenario == "member":
        async with api.db.transaction() as tx:
            await tx.run("UPDATE players SET role='member' WHERE tg=22")

    expected = {
        "empty": "No registration requests are awaiting review.",
        "submitted": "One registration request is awaiting review for Applicant Name.",
        "member": "Please ask a team admin for help with that request.",
    }[scenario]
    calls = 0

    async def complete(cfg, messages, options):
        nonlocal calls
        calls += 1
        name = "read_registration_requests"
        available = {option["function"]["name"] for option in options}
        assert (name in available) == (scenario != "member")
        if messages[-1]["role"] == "tool":
            applicants = ["Applicant Name"] if scenario == "submitted" else []
            assert scenario != "member"
            assert json.loads(messages[-1]["content"]) == {
                "count": len(applicants),
                "applicants": applicants,
            }
            return dict(content=expected)
        if scenario == "member":
            assert "Applicant Name" not in messages[1]["content"]
        return dict(
            tool_calls=[dict(id="queue", function=dict(name=name, arguments="{}"))]
        )

    monkeypatch.setattr(hybrid, "complete", complete)
    telegram_id = 22 if scenario == "member" else 11
    reply = await send("Any pending registration requests?", tg=telegram_id)
    assert reply["text"] == expected
    assert not reply["buttons"]
    assert calls == (1 if scenario == "member" else 2)


@pytest.fixture
async def team(api):
    from alliance.attendance import snapshot

    owner = await login(api, 11)
    await create(api, owner)
    await create(api, owner, 12)
    await login(api, 22)
    await login(api, 33)
    await submitted_registration(api, 33, "Player 33")
    async with api.db.transaction() as tx:
        await tx.run("UPDATE players SET role='member', active=0 WHERE tg=22")
        await tx.run("INSERT INTO groups VALUES(1,'Juniors')")
        await tx.run("INSERT INTO memberships SELECT id,1 FROM players WHERE tg=22")
        await tx.run("UPDATE events SET cancelled=1 WHERE start='2030-01-01T12:00'")
        return await snapshot(tx, await tx.identify(11, "Player 11"))


LOCAL = "2029-12-31T12:00"


async def test_notice_requires_unambiguous_audience(team):
    for scope in (
        {},
        {"audience": "group"},
        {"audience": "everyone", "group": "Juniors"},
    ):

        async def send(messages, options):
            item = dict(action="remind", entry=1, **scope)
            fn = dict(name="draft_notice", arguments=json.dumps(dict(items=[item])))
            return dict(tool_calls=[dict(function=fn)])

        with pytest.raises(hybrid.Problem, match="audience|specify"):
            await hybrid.turn(team, LOCAL, "Remind Juniors", [], None, send)
    item = dict(entry=1, action="remind", audience="group", group="Juniors")
    plan = hybrid.build(team, LOCAL, "draft_notice", [item])
    assert "Juniors" in plan["preview"] and "Player 11" not in plan["preview"]
    assert plan["actions"][0]["targets"] == [
        next(p["id"] for p in team["players"] if p["name"] == "Player 22")
    ]
    item = dict(entry=1, action="remind", audience="everyone")
    assert "Everyone" in hybrid.build(team, LOCAL, "draft_notice", [item])["preview"]


def test_cancellation_skips_inactive_dates(team):
    items = [dict(action="cancel", entry=i) for i in (1, 2)]
    plan = hybrid.build(team, LOCAL, "draft_event_status", items)
    assert len(plan["actions"]) == 1
    assert "10am" in plan["preview"] and "12pm" not in plan["preview"]
    with pytest.raises(hybrid.Problem, match="already cancelled"):
        hybrid.build(team, LOCAL, "draft_event_status", items[1:])


def test_player_drafts_preserve_active_flag(team):
    for item, active in [
        (dict(action="remove_from_group", person="Player 22", group="Juniors"), False),
        (dict(action="approve", person="Player 33"), True),
    ]:
        plan = hybrid.build(team, LOCAL, "draft_team", [item])
        assert plan["actions"][0]["active"] is active


def test_invitation_visibility(team):
    team["invites"] = [dict(event=team["events"][0]["id"], player=None)]
    assert hybrid.context(team, LOCAL)["calendar"][0]["guest_invitations"] == [
        "Unclaimed code"
    ]
    team["role"] = "member"
    assert "guest_invitations" not in hybrid.context(team, LOCAL)["calendar"][0]
    assert "draft_notice" not in [
        t["function"]["name"] for t in hybrid.tools("member", None)
    ]


def test_early_departure_requires_known_end():
    event = dict(start="2030-01-01T09:00", end=None)
    for end, expected in [
        (None, "unknown"),
        ("2030-01-01T11:00", True),
        ("2030-01-01T10:00", False),
    ]:
        event["end"] = end
        assert (
            hybrid.fields(dict(departure="10:00"), False, event)["leaving_early"]
            == expected
        )


async def test_hybrid_context_and_followup(team):
    first = team["events"][0]
    next(p for p in team["players"] if p["id"] == team["me"])["gender"] = "Female"
    team["replies"].append(
        dict(
            event=first["id"], player=team["me"], answer="yes", remark="bringing cones"
        )
    )
    ctx = hybrid.context(team, LOCAL)
    assert "telegram_id" not in json.dumps(ctx)
    assert "bringing cones" not in json.dumps(ctx)
    assert "location" not in ctx["calendar"][1]
    assert (
        next(p for p in ctx["calendar"][0]["players"] if p.get("you"))["gender"]
        == "Female"
    )

    async def send(messages, options):
        if messages[-1]["role"] == "tool":
            assert messages[-1]["tool_call_id"] == "lookup"
            rows = json.loads(messages[-1]["content"])["1"]["players"]
            own = next(p for p in rows if p.get("you"))
            assert (own["gender"], own["note"]) == ("Female", "bringing cones")
            return dict(content="Bringing cones.")
        assert messages[-2]["content"] == "You're attending."
        fn = dict(name="read_team", arguments='{"entries":[1],"notes":true}')
        return dict(tool_calls=[dict(id="lookup", function=fn)])

    history = [
        dict(role="user", content="Am I in?"),
        dict(role="assistant", content="You're attending."),
    ]
    assert await hybrid.turn(team, LOCAL, "And my note?", history, None, send) == (
        "Bringing cones.",
        None,
    )


async def test_guest_projection_and_tools(team):
    team["role"] = "guest"
    team["events"][0]["attendees"] = ["Guest", "Member"]
    team["replies"].append(
        dict(
            event=team["events"][0]["id"],
            player=-1,
            answer="limited",
            remark="private note",
        )
    )
    ctx = hybrid.context(team, LOCAL)
    assert len(ctx["calendar"]) == 1 and "roster" not in ctx
    details = hybrid.details(team, team["events"][0], notes=True)
    assert "players" not in details and "private note" not in json.dumps([ctx, details])

    async def send(messages, options):
        assert {o["function"]["name"] for o in options} == {"read_team", "draft_rsvps"}
        return dict(
            tool_calls=[dict(function=dict(name="draft_event_edits", arguments="{}"))]
        )

    with pytest.raises(hybrid.Problem):
        await hybrid.turn(team, LOCAL, "Cancel training", [], None, send)


async def test_bulk_confirmation_rolls_back_on_conflict(api, chat):
    owner, _, send = chat
    await create(api, owner, 12)
    from alliance import conversation
    from alliance.attendance import snapshot

    async with api.db.transaction() as tx:
        player = await tx.identify(11, "Player 11")
        data = await snapshot(tx, player)
        ctx = await conversation.state(tx, player, data)
        plan = hybrid.build(
            data,
            LOCAL,
            "draft_event_edits",
            [dict(entry=i, start="2030-01-01T15:00") for i in (1, 2)],
        )
        _, buttons, _ = await conversation.remember(
            tx, player, ctx, "move both", (plan["preview"], plan)
        )
    result = await send(buttons[0][0][1], True)
    assert "I couldn’t save those changes" in result["text"]
    assert (await state(api, owner)).json()["events"] == data["events"]


@pytest.fixture
def confirm_draft(api, chat):
    from alliance import conversation
    from alliance.attendance import snapshot

    async def confirm(tool, item):
        async with api.db.transaction() as tx:
            player = await tx.identify(11, "Player 11")
            data = await snapshot(tx, player)
            ctx = await conversation.state(tx, player, data)
            plan = hybrid.build(data, LOCAL, tool, [item])
            _, buttons, _ = await conversation.remember(
                tx, player, ctx, item.get("action", tool), (plan["preview"], plan)
            )
        return await chat[2](buttons[0][0][1], True)

    return confirm


async def test_event_edit_and_invitation_receipts(api, chat, confirm_draft):
    owner, event, send = chat
    update = await confirm_draft("draft_renames", dict(entry=1, title="Friendly Match"))
    assert update["text"] == "Updated Friendly Match on Tuesday 1 Jan 10am."
    assert (await state(api, owner)).json()["events"][0]["title"] == "Friendly Match"
    invite = await confirm_draft("draft_team", dict(action="invite", entry=1))
    intro, join = invite["text"].splitlines()
    assert "guest invitation for Friendly Match" in intro
    assert "privately" in intro and join.startswith("/join ")
    assert (await send(join, tg=22))[
        "text"
    ] == "You’re in! Open /events to see your event and RSVP."
    assert len((await state(api, owner)).json()["invites"]) == 1
    assert (await send(f"show:{event}", True, 22))["buttons"]


@pytest.mark.parametrize("send_at", [None, "2030-01-01T09:00"])
async def test_notice_receipt_and_delivery(api, confirm_draft, send_at):
    await login(api, 22)
    async with api.db.transaction() as tx:
        await tx.run("UPDATE players SET role='member' WHERE tg=22")
    receipt = await confirm_draft(
        "draft_notice",
        dict(entry=1, action="remind", audience="everyone", send_at=send_at),
    )
    async with api.db.transaction() as tx:
        delivery = await tx.one("SELECT body,due FROM deliveries WHERE tg=22")
        assert json.loads(delivery["body"])["buttons"][0][0][0] == "View event"
    if send_at:
        assert receipt["text"] == (
            "I’ve scheduled the RSVP reminder for Tuesday 1 Jan 9am. It’s queued for 2 people."
        )
        assert (
            delivery["due"]
            == datetime.fromisoformat(send_at)
            .replace(tzinfo=api.db.cfg.zone)
            .timestamp()
        )
    else:
        assert receipt["text"] == "The RSVP reminder is queued for 2 people."
        bot = AsyncMock()
        for _ in range(3):
            assert await deliver_one(api.db, bot)
        member_text = next(
            call.args[1]
            for call in bot.send_message.await_args_list
            if call.args[0] == 22
        )
        assert member_text.startswith(
            "Quick reminder to RSVP for Training on Tuesday 1 Jan 10am"
        )
        assert member_text.endswith("Tap View event to reply.")


def test_long_preview_asks_to_split(team):
    items = [
        dict(start=f"2030-01-{day:02}T11:00", title="x" * 60, location="y" * 60)
        for day in range(2, 30)
    ]
    with pytest.raises(hybrid.Problem, match="split it into smaller batches"):
        hybrid.build(team, LOCAL, "draft_new_events", items)


@pytest.mark.parametrize("correction", ["fail", "invalid", "unsure"])
async def test_failed_or_ambiguous_correction_revokes_button(api, chat, correction):
    owner, _, send = chat
    old = (await send("no"))["buttons"][0][0][1]
    assert not (await send(correction))["buttons"]
    assert "expired" in (await send(old, True))["text"]
    assert not (await state(api, owner)).json()["replies"]
    review = await send("Confirm")
    assert "Unanswered → No" in review["text"]
    assert review["buttons"][0][0][1] != old


async def test_button_expires_before_model_call_finishes(api, chat, monkeypatch):
    from alliance import conversation

    owner, _, send = chat
    old = (await send("no"))["buttons"][0][0][1]

    async def correct(cfg, messages, options):
        async with api.db.transaction() as tx:
            p = await tx.identify(11, "Player 11")
            with pytest.raises(hybrid.Problem, match="expired"):
                await conversation.decide(tx, p, old)
        return dict(
            tool_calls=[
                dict(
                    function=dict(
                        name="draft_rsvps",
                        arguments='{"items":[{"entry":1,"answer":"yes"}]}',
                    )
                )
            ]
        )

    monkeypatch.setattr(hybrid, "complete", correct)
    revised = await send("Actually yes")
    assert "Unanswered → Yes" in revised["text"]
    assert "expired" in (await send(old, True))["text"]
    assert "is set to Yes" in (await send(revised["buttons"][0][0][1], True))["text"]
    assert (await state(api, owner)).json()["replies"][0]["answer"] == "yes"


def test_event_operations_are_disjoint(team):
    from pydantic import ValidationError

    title = dict(entry=1, title="Friendly Match")
    plan = hybrid.build(team, LOCAL, "draft_renames", [title])
    assert "Title · Training → Friendly Match" in plan["preview"]
    assert plan["actions"][0]["event_type"] == "Training"
    for tool, item in [
        ("draft_renames", dict(title, event_type="Scrim")),
        ("draft_new_events", dict(title, start="2030-01-01T11:00", location="Field")),
        ("draft_event_edits", title),
        ("draft_event_status", dict(title, action="cancel")),
    ]:
        with pytest.raises(ValidationError):
            hybrid.build(team, LOCAL, tool, [item])


async def test_no_mixed_create_and_edit(team):
    async def send(messages, options):
        return dict(
            tool_calls=[
                dict(function=dict(name=name, arguments=json.dumps(dict(items=[item]))))
                for name, item in [
                    (
                        "draft_new_events",
                        dict(start="2030-01-02T09:00", location="Park"),
                    ),
                    ("draft_event_edits", dict(entry=1, location="Field")),
                ]
            ]
        )

    with pytest.raises(hybrid.Problem, match="one kind"):
        await hybrid.turn(team, LOCAL, "Create two trainings", [], None, send)


def test_preview_includes_derived_changes(team):
    team["events"][0]["end"] = "2030-01-01T11:00"
    plan = hybrid.build(
        team,
        LOCAL,
        "draft_event_edits",
        [dict(entry=1, start="2030-01-01T14:00", location="Field")],
    )
    for text in (
        "Start · Tuesday 1 Jan 10am → Tuesday 1 Jan 2pm",
        "End · Tuesday 1 Jan 11am → Tuesday 1 Jan 3pm",
        "Venue · Park → Field",
    ):
        assert text in plan["preview"]
    plan = hybrid.build(
        team,
        LOCAL,
        "draft_event_edits",
        [dict(entry=1, start="2031-01-01T10:00")],
    )
    assert (
        "Start · Tuesday 1 Jan 2030 10am → Wednesday 1 Jan 2031 10am" in plan["preview"]
    )
    team["replies"].append(
        dict(
            event=team["events"][0]["id"],
            player=team["me"],
            answer="yes",
            version=1,
            arrival="10:15",
            departure="10:45",
            remark="cones",
        )
    )
    plan = hybrid.build(team, LOCAL, "draft_rsvps", [dict(entry=1, answer="no")])
    assert "Arrival · 10:15am → unset" in plan["preview"]
    assert "Departure · 10:45am → unset" in plan["preview"]
    assert plan["actions"][0]["remark"] == "cones"


@pytest.mark.parametrize(
    "fields",
    [
        {},
        dict(timing="range", arrival="11:00"),
        dict(timing="range", arrival="11:00", departure="09:00"),
        dict(timing="arrival", arrival="10:30", departure="11:00"),
        dict(answer="clear", remark="keep"),
        dict(arrival="09:00"),
    ],
)
async def test_invalid_rsvp_gets_no_draft(team, fields):
    async def send(messages, options):
        args = json.dumps(
            dict(items=[dict(entry=1, answer="yes"), dict(entry=1, **fields)])
        )
        return dict(
            tool_calls=[dict(function=dict(name="draft_rsvps", arguments=args))]
        )

    with pytest.raises(hybrid.Problem) as caught:
        await hybrid.turn(team, LOCAL, "Change my attendance", [], None, send)
    assert "one change per event" not in str(caught.value)


@pytest.mark.parametrize(
    ("phase", "change"),
    [
        (phase, change)
        for phase in ("model", "delivery", "confirm")
        for change in ("unrelated_rsvp", "player_edit", "group_removed")
    ]
    + [("confirm", "admin_demoted")],
)
async def test_membership_draft_checks_relevant_changes(
    api, chat, monkeypatch, phase, change
):
    owner, event, send = chat
    async with api.db.transaction() as tx:
        await tx.run("INSERT INTO groups(id,name) VALUES(1,'AO')")
        await tx.run(
            "INSERT INTO players(tg,name,aliases,role) VALUES(22,'Ryan',?,'member')",
            '["bz"]',
        )
        await tx.run("INSERT INTO players(tg,name,role) VALUES(33,'Teammate','member')")
        await tx.run(
            "INSERT INTO players(tg,name,role) VALUES(44,'Second admin','admin')"
        )
    teammate = await login(api, 33)

    async def change_team():
        if change == "unrelated_rsvp":
            result = await act(
                api,
                teammate,
                "reply",
                event=event,
                event_version=1,
                version=0,
                answer="yes",
            )
        elif change == "player_edit":
            ryan = next(
                p
                for p in (await state(api, owner)).json()["players"]
                if p["name"] == "Ryan"
            )
            result = await act(
                api,
                owner,
                "player",
                id=ryan["id"],
                version=ryan["version"],
                name="Ryan Tan",
                role="member",
                active=True,
                gender=ryan["gender"],
                groups=[],
            )
        elif change == "group_removed":
            result = await act(api, owner, "remove_group", id=1, name="AO")
        else:
            admin = next(
                p
                for p in (await state(api, owner)).json()["players"]
                if p["telegram_id"] == 44
            )
            result = await act(
                api,
                owner,
                "player",
                id=admin["id"],
                version=admin["version"],
                name=admin["name"],
                role="member",
                active=True,
                gender=admin["gender"],
                groups=[],
            )
        assert result.is_success

    async def complete(cfg, messages, options):
        if phase == "model":
            await change_team()
        args = {"items": [{"action": "add_to_group", "person": "bz", "group": "AO"}]}
        return dict(
            tool_calls=[
                dict(function=dict(name="draft_team", arguments=json.dumps(args)))
            ]
        )

    monkeypatch.setattr(hybrid, "complete", complete)
    conflict = change != "unrelated_rsvp"
    draft = await send("add bz to AO group", tg=44)
    if conflict and phase == "model":
        assert "Team details changed" in draft["text"]
        assert not draft["buttons"]
    else:
        assert draft["text"].startswith("I can add Ryan to AO.")
        if phase == "delivery":
            await change_team()
        bot = AsyncMock()
        bot.send_message.return_value.message_id = 101
        assert await deliver_one(api.db, bot)
        sent = bot.send_message.await_args
        if conflict and phase == "delivery":
            assert "Team details changed" in sent.args[1]
            assert sent.kwargs["reply_markup"] is None
        else:
            assert sent.args[1] == draft["text"]
            assert sent.kwargs["reply_markup"] is not None
        if phase == "confirm":
            await change_team()
        result = await send(draft["buttons"][0][0][1], True, tg=44)
        if conflict:
            assert "expired" in result["text"]
        else:
            assert result["text"] == "Ryan is now in AO."

    ryan = next(
        p for p in (await state(api, owner)).json()["players"] if p["telegram_id"] == 22
    )
    assert ryan["groups"] == ([] if conflict else [1])


@pytest.mark.parametrize(("count", "conflict"), [(1, False), (4, False), (4, True)])
async def test_group_confirmation(api, chat, monkeypatch, count, conflict):
    owner, _, send = chat
    names = (
        ["Amelia Koh"] if count == 1 else ["Ben Tan", "Ben Lee", "Ben Koh", "Ben Lim"]
    )
    async with api.db.transaction() as tx:
        await tx.run("INSERT INTO groups VALUES(1,'Mixed'),(2,'Div 1')")
        for i, name in enumerate(names, 20):
            await tx.run(
                "INSERT INTO players(tg,name,role,active) VALUES(?,?,'member',?)",
                i,
                name,
                int(i != 23),
            )
            await tx.run(
                "INSERT INTO memberships SELECT id,1 FROM players WHERE tg=?", i
            )

    async def model(cfg, messages, options):
        action = (
            "remove_from_group"
            if messages[-1]["content"].startswith("remove")
            else "add_to_group"
        )
        items = [dict(action=action, person=name, group="div 1") for name in names]
        return dict(
            tool_calls=[
                dict(
                    function=dict(
                        name="draft_team", arguments=json.dumps(dict(items=items))
                    )
                )
            ]
        )

    monkeypatch.setattr(hybrid, "complete", model)

    async def members():
        return {
            p["name"]: (sorted(p["groups"]), p["active"], p["version"])
            for p in (await state(api, owner)).json()["players"]
            if p["name"] in names
        }

    before = await members()
    preview = await send("add these players to div 1")
    summary = (
        "I can add Amelia Koh to Div 1."
        if count == 1
        else "I can add 4 players to Div 1."
    )
    assert preview["text"].startswith(summary)
    assert all(name in preview["text"] for name in names)
    assert await members() == before
    if conflict:
        # Fail the fourth write after the first three have run.
        async with api.db.transaction() as tx:
            await tx.run("""CREATE TRIGGER fail_last BEFORE UPDATE ON players
                WHEN OLD.name='Ben Lim' BEGIN SELECT RAISE(ABORT, 'conflict'); END""")
    token = preview["buttons"][0][0][1]
    result = await send(token, True)
    if conflict:
        assert "I couldn’t save those changes" in result["text"]
        assert await members() == before
        return
    assert result["text"] == (
        "Amelia Koh is now in Div 1." if count == 1 else "Added 4 players to Div 1."
    )
    assert await members() == {
        n: ([1, 2], active, v + 1) for n, (_, active, v) in before.items()
    }
    assert "expired" in (await send(token, True))["text"]
    removal = await send("remove these players from div 1")
    summary = (
        "I can remove Amelia Koh from Div 1."
        if count == 1
        else "I can remove 4 players from Div 1."
    )
    assert removal["text"].startswith(summary)
    assert (await send(removal["buttons"][0][0][1], True))["text"] == (
        "Removed Amelia Koh from Div 1."
        if count == 1
        else "Removed 4 players from Div 1."
    )
    assert await members() == {
        n: ([1], active, v + 2) for n, (_, active, v) in before.items()
    }


def test_membership_batch_validation(team):
    add = dict(action="add_to_group", person="Player 11", group="Juniors")

    def plan(*items):
        return hybrid.build(team, LOCAL, "draft_team", list(items))

    partial = plan(add, dict(add, person="Player 22"))
    assert len(partial["actions"]) == 1
    assert "Already up to date: Player 22" in partial["preview"]
    for second, message in [
        (add, "only once"),
        (dict(add, person="Missing"), "full name as it appears on the roster"),
        (dict(add, person="Player 33"), "approved"),
        (dict(add, group="Mixed"), "one group"),
        (dict(add, action="remove_from_group"), "one group"),
        (dict(action="approve", person="Player 33"), "one group"),
    ]:
        with pytest.raises(hybrid.Problem, match=message):
            plan(add, second)
    with pytest.raises(hybrid.Problem, match="already up to date"):
        plan(dict(add, person="Player 22"))
    team["role"] = "member"
    with pytest.raises(hybrid.Problem, match="Access denied"):
        plan(add, dict(add, person="Player 22"))


async def test_last_minute_button_and_confirmation(api, chat, monkeypatch):
    from alliance import attendance

    owner, event, send = chat
    start = int(datetime(2030, 1, 1, 10, tzinfo=api.db.cfg.zone).timestamp())
    monkeypatch.setattr(attendance, "now", lambda: start - 60)
    async with api.db.transaction() as tx:
        await tx.run("UPDATE reminder_settings SET mode='off'")
    await send(f"vote:{event}:1:0:yes", True)
    draft = await send("no")
    assert len((await state(api, owner)).json()["events"][0]["attendance_changes"]) == 1
    await send(draft["buttons"][0][0][1], True)
    changes = (await state(api, owner)).json()["events"][0]["attendance_changes"]
    assert [(c["previous_answer"], c["answer"]) for c in changes] == [
        ("yes", "no"),
        ("", "yes"),
    ]


async def test_change_query_in_private_chat(api, chat, monkeypatch):
    from alliance import attendance
    from alliance import chat as telegram

    owner, event, send = chat
    query = "Who changed attendance for tomorrow’s training?"
    start = int(datetime(2030, 1, 1, 10, tzinfo=api.db.cfg.zone).timestamp())
    local = "2029-12-31T09:59"
    monkeypatch.setattr(telegram, "local_time", lambda tx: local)
    monkeypatch.setattr(attendance, "now", lambda: start - 86400)

    async def complete(cfg, messages, options):
        assert messages[-1]["content"] == query
        assert "attendance_changes" not in messages[1]["content"]
        fn = dict(name="read_attendance_changes", arguments='{"entry":1}')
        return dict(tool_calls=[dict(id="changes", function=fn)])

    monkeypatch.setattr(hybrid, "complete", complete)
    early = await send(query)
    assert "only track RSVP changes in the 24 hours before" in early["text"]
    assert "tracking starts on Monday 31 Dec 10am" in early["text"]
    local = "2029-12-31T10:00"
    assert "no last-minute RSVP changes recorded" in (await send(query))["text"]
    for version, answer in enumerate(["yes", "no", "yes"]):
        result = await act(
            api,
            owner,
            "reply",
            event=event,
            event_version=1,
            version=version,
            answer=answer,
        )
        assert result.is_success
    reply = await send(query)
    assert not reply["buttons"]
    assert reply["text"].splitlines()[1:] == [
        "Last-minute RSVP changes · 1 player",
        "Player 11 · No → Yes · Monday 31 Dec 10am",
        "Player 11 · Yes → No · Monday 31 Dec 10am",
        "Player 11 · Unanswered → Yes · Monday 31 Dec 10am",
    ]
    for tg in (22, 33):
        user = await login(api, tg)
        if tg == 22:
            async with api.db.transaction() as tx:
                await tx.run("UPDATE players SET role='member' WHERE tg=22")
        else:
            invite = await act(api, owner, "invite", event=event, version=1)
            await act(api, user, "redeem", code=invite.json()["code"])
        denied = await send(query, tg=tg)
        assert denied["text"] == "Please ask a team admin for help with that request."


async def test_change_query_filters_after_kickoff(team):
    event = team["events"][0]
    event["attendance_changes"] = [
        dict(player=player, previous_answer=before, answer=after, changed_at=1893456000)
        for player, before, after in [
            (1, "limited", ""),
            (1, "yes", "limited"),
            (1, "no", "yes"),
            (2, "", "limited"),
            (3, "", "no"),
        ]
    ]

    def report(kind):
        lookup = hybrid.ChangeLookup(entry=1, filter=kind)
        return hybrid.change_report(team, "2030-01-01T11:00", lookup).splitlines()[2:]

    assert len(report("withdrawals")) == 1
    assert "Limited (0.5) → Unanswered" in report("withdrawals")[0]
    assert len(report("joins")) == 2
    assert len(report("repeated")) == 3
    for role in ["guest", "member"]:
        team["role"] = role
        assert "read_attendance_changes" not in [
            tool["function"]["name"] for tool in hybrid.tools(role, None)
        ]
        with pytest.raises(hybrid.Problem):
            report("all")


@pytest.mark.parametrize("answer", ["**No**", r"\*\*No\*\*"])
async def test_telegram_bold_answer(answer):
    bot = AsyncMock()
    body = dict(text=f"Only {answer} for **A & B**.", view={"hybrid": {}})
    expected = InputRichMessage(markdown="Only **No** for **A & B**.")
    await deliver_message(bot, 11, body, None, False)
    bot.send_rich_message.assert_awaited_once_with(
        11, rich_message=expected, reply_markup=None
    )
    body["menu_message"] = 42
    await deliver_message(bot, 11, body, None, False)
    bot.edit_message_text.assert_awaited_once_with(
        chat_id=11, message_id=42, rich_message=expected, reply_markup=None
    )


async def test_native_markdown_passes_through():
    bot = AsyncMock()
    text = "# RSVP\n- *Yes*\n- ~~No~~\n\n> [Details](https://example.org)"
    await deliver_message(bot, 11, dict(text=text, view={"hybrid": {}}), None, False)
    assert bot.send_rich_message.await_args.kwargs["rich_message"].markdown == text
    bot.send_message.assert_not_awaited()


@pytest.mark.parametrize("edit", [True, False])
async def test_rich_message_rejected(edit):
    bot = AsyncMock()
    body = dict(text="**No**", view={"hybrid": {}})
    error = TelegramBadRequest(method=None, message="Bad Request: invalid rich message")
    if edit:
        body["menu_message"] = 42
        bot.edit_message_text.side_effect = [error, True]
    else:
        bot.send_rich_message.side_effect = error
    await deliver_message(bot, 11, body, None, False)
    if edit:
        assert bot.edit_message_text.await_count == 2
        bot.edit_message_text.assert_awaited_with(
            chat_id=11, message_id=42, text="**No**", reply_markup=None
        )
        bot.send_message.assert_not_awaited()
    else:
        bot.send_rich_message.assert_awaited_once()
        bot.send_message.assert_awaited_once_with(11, "**No**", reply_markup=None)


@pytest.mark.parametrize("view", [None, {"hybrid": {}, "token": "draft"}])
async def test_telegram_preserves_literal_text(view):
    bot = AsyncMock()
    text = "**No** & team"
    await deliver_message(bot, 11, dict(text=text, view=view), None, False)
    bot.send_message.assert_awaited_once_with(11, text, reply_markup=None)


@pytest.mark.parametrize(
    "text", ["<tg-button>Go</tg-button>", "![A](https://example.org/a)"]
)
async def test_model_controls_and_media_stay_literal(text):
    bot = AsyncMock()
    await deliver_message(bot, 11, dict(text=text, view={"hybrid": {}}), None, False)
    bot.send_rich_message.assert_not_awaited()
    bot.send_message.assert_awaited_once_with(11, text, reply_markup=None)


async def test_rich_network_error_does_not_duplicate_send():
    bot = AsyncMock()
    bot.send_rich_message.side_effect = TelegramNetworkError(
        method=None, message="offline"
    )
    with pytest.raises(TelegramNetworkError):
        await deliver_message(
            bot, 11, dict(text="**No**", view={"hybrid": {}}), None, False
        )
    bot.send_message.assert_not_awaited()
