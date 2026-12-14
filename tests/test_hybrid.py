import json
from unittest.mock import AsyncMock

import pytest
from conftest import act, create, login, state

from alliance import hybrid
from alliance.chat import deliver_one, process_one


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
        if question == "invalid":
            items.append(dict(entry=99, answer="yes"))
        fn = dict(name="draft_rsvps", arguments=json.dumps(dict(items=items)))
        return dict(tool_calls=[dict(id="1", function=fn)])

    monkeypatch.setattr(hybrid, "complete", complete)

    async def send(text, button=False, tg=11):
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
        assert await process_one(api.db)
        async with api.db.transaction() as tx:
            return json.loads(
                (await tx.one("SELECT body FROM deliveries ORDER BY id DESC LIMIT 1"))[
                    "body"
                ]
            )

    return owner, event, send


async def test_only_latest_button_can_save_once(api, chat):
    owner, event, send = chat
    old = (await send("no"))["buttons"][0][0][1]
    await send(old)
    current = (await send("Confirm"))["buttons"][0][0][1]
    assert current != old
    assert "expired" in (await send(old, True))["text"]
    invite = await act(api, owner, "invite", event=event, version=1)
    guest = await login(api, 22)
    assert (await act(api, guest, "redeem", code=invite.json()["code"])).is_success
    current = (await send("no"))["buttons"][0][0][1]
    assert "expired" in (await send(current, True, 22))["text"]
    assert not (await state(api, owner)).json()["replies"]
    assert "Saved" in (await send(current, True))["text"]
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
        assert "Team data changed" in str(bot.send_message.await_args)
        assert "Park" not in str(bot.send_message.await_args)
    assert "expired" in (await send(confirm[1], True))["text"]
    assert not (await state(api, owner)).json()["replies"]


async def test_fail_closed(api, chat):
    owner, _, send = chat
    assert "/events" in (await send("fail"))["text"]
    assert not (await send("invalid"))["buttons"]
    assert "changed" in (await send("race"))["text"]
    assert not (await state(api, owner)).json()["replies"]


@pytest.fixture
async def team(api):
    from alliance.attendance import snapshot

    owner = await login(api, 11)
    await create(api, owner)
    await create(api, owner, 12)
    await login(api, 22)
    await login(api, 33)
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
    assert "10:00" in plan["preview"] and "12:00" not in plan["preview"]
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
    team["replies"].append(
        dict(
            event=first["id"], player=team["me"], answer="yes", remark="bringing cones"
        )
    )
    ctx = hybrid.context(team, LOCAL)
    assert "telegram_id" not in json.dumps(ctx)
    assert "bringing cones" not in json.dumps(ctx)
    assert "location" not in ctx["calendar"][1]

    async def send(messages, options):
        if messages[-1]["role"] == "tool":
            assert messages[-1]["tool_call_id"] == "lookup"
            assert "bringing cones" in messages[-1]["content"]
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
    assert "Saved" not in result["text"]
    assert (await state(api, owner)).json()["events"] == data["events"]


@pytest.mark.parametrize("correction", ["fail", "invalid", "unsure"])
async def test_failed_or_ambiguous_correction_revokes_button(api, chat, correction):
    owner, _, send = chat
    old = (await send("no"))["buttons"][0][0][1]
    assert not (await send(correction))["buttons"]
    assert "expired" in (await send(old, True))["text"]
    assert not (await state(api, owner)).json()["replies"]
    review = await send("Confirm")
    assert "unset → no" in review["text"]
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
    assert "unset → yes" in revised["text"]
    assert "expired" in (await send(old, True))["text"]
    assert "Saved" in (await send(revised["buttons"][0][0][1], True))["text"]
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
        "Start · 2030-01-01T10:00 → 2030-01-01T14:00",
        "End · 2030-01-01T11:00 → 2030-01-01T15:00",
        "Venue · Park → Field",
    ):
        assert text in plan["preview"]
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
    assert "Arrival · 10:15 → unset" in plan["preview"]
    assert "Departure · 10:45 → unset" in plan["preview"]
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


@pytest.mark.parametrize("conflict", [False, True])
async def test_bulk_group_confirmation(api, chat, monkeypatch, conflict):
    owner, _, send = chat
    names = ["Ben Tan", "Ben Lee", "Ben Koh", "Ben Lim"]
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
    preview = await send("add all 4 bens to group div 1")
    assert "Add 4 players to Div 1" in preview["text"]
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
        assert "Unable to save" in result["text"]
        assert await members() == before
        return
    assert "Saved 4" in result["text"]
    assert await members() == {
        n: ([1, 2], active, v + 1) for n, (_, active, v) in before.items()
    }
    assert "expired" in (await send(token, True))["text"]
    removal = await send("remove all 4 bens from div 1")
    assert "Remove 4 players from Div 1" in removal["text"]
    assert "Saved 4" in (await send(removal["buttons"][0][0][1], True))["text"]
    assert await members() == {
        n: ([1], active, v + 2) for n, (_, active, v) in before.items()
    }


def test_membership_batch_validation(team):
    add = dict(action="add_to_group", person="Player 11", group="Juniors")

    def plan(*items):
        return hybrid.build(team, LOCAL, "draft_team", list(items))

    partial = plan(add, dict(add, person="Player 22"))
    assert len(partial["actions"]) == 1
    assert "Already up to date · Player 22" in partial["preview"]
    for second, message in [
        (add, "only once"),
        (dict(add, person="Missing"), "unique full name"),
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
