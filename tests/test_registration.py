import json
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from conftest import act, create, login, state, submitted_registration

from alliance import hybrid
from alliance.chat import deliver_one, process_one
from alliance.core import Problem, now
from alliance.drafts import unique


@pytest.fixture
def telegram(api, cfg):
    update_ids = count(1000)
    message_ids = count(5000)
    sent = []
    messages = {}
    bot_id = int(cfg.telegram_bot_token.split(":", 1)[0])

    def user(tg, name, bot=False):
        return {"id": tg, "first_name": name, "is_bot": bot}

    async def deliver(tg, text, *, reply_markup):
        message = {
            "message_id": next(message_ids),
            "date": now(),
            "chat": {"id": tg, "type": "private"},
            "from": user(bot_id, "Alliance", bot=True),
            "text": text,
        }
        messages[tg, message["message_id"]] = (message, reply_markup)
        sent.append((message, reply_markup))
        return SimpleNamespace(message_id=message["message_id"])

    async def deliver_rich(tg, *, rich_message, reply_markup):
        return await deliver(tg, rich_message.markdown, reply_markup=reply_markup)

    async def edit(*, chat_id, message_id, reply_markup, text=None, rich_message=None):
        if rich_message is not None:
            text = rich_message.markdown
        message = {**messages[chat_id, message_id][0], "text": text}
        messages[chat_id, message_id] = (message, reply_markup)
        sent.append((message, reply_markup))

    async def clear_keyboard(*, chat_id, message_id):
        messages[chat_id, message_id] = (messages[chat_id, message_id][0], None)

    bot = AsyncMock()
    bot.send_message.side_effect = deliver
    bot.send_rich_message.side_effect = deliver_rich
    bot.edit_message_text.side_effect = edit
    bot.edit_message_reply_markup.side_effect = clear_keyboard

    async def send(tg, text, *, callback=False, reply=None):
        update_id = next(update_ids)
        sender = user(tg, f"Player {tg}")
        message = {
            "message_id": update_id,
            "date": now(),
            "chat": {"id": tg, "type": "private"},
            "from": sender,
            "text": text,
        }
        if reply:
            message["reply_to_message"] = reply
        update = {"update_id": update_id}
        if callback:
            update["callback_query"] = {
                "id": str(update_id),
                "from": sender,
                "message": callback if isinstance(callback, dict) else message,
                "chat_instance": "registration-test",
                "data": text,
            }
        else:
            update["message"] = message
        response = await api.post(
            "/telegram/webhook",
            json=update,
            headers={"X-Telegram-Bot-Api-Secret-Token": cfg.telegram_webhook_secret},
        )
        assert response.is_success
        assert await process_one(api.db)
        sent.clear()
        while await deliver_one(api.db, bot):
            pass
        assert sent[-1][0]["chat"]["id"] == tg
        return sent[-1]

    return send, sent


def button(result, label):
    return next(
        item.callback_data
        for row in result[1].inline_keyboard
        for item in row
        if item.text == label
    )


async def tap(send, tg, result, label):
    source = result[0] if result[0]["chat"]["id"] == tg else True
    return await send(tg, button(result, label), callback=source)


async def submit(send, name="  ash   tan  "):
    start = await send(22, "/start")
    prompt = await tap(send, 22, start, "Register")
    assert prompt[1].force_reply
    assert prompt[0]["message_id"] != start[0]["message_id"]
    assert "Reply with your full name" in prompt[0]["text"]
    assert "Player 22" not in prompt[0]["text"]
    assert (
        "Continue registration"
        == (await send(22, "unrelated text"))[1].inline_keyboard[0][0].text
    )
    gender = await send(22, name, reply=prompt[0])
    assert gender[0]["message_id"] == start[0]["message_id"]
    assert [item.text for item in gender[1].inline_keyboard[0]] == ["Male", "Female"]
    invalid = button(gender, "Female").removesuffix("Female") + "Unspecified"
    assert (
        "Choose Male or Female" in (await send(22, invalid, callback=True))[0]["text"]
    )
    preview = await tap(send, 22, gender, "Female")
    assert "Display name: Ash Tan" in preview[0]["text"]
    assert "Gender: Female" in preview[0]["text"]
    alias = await tap(send, 22, preview, "Add alias")
    stale = await send(22, "Old name", reply=prompt[0])
    assert "out of date" in stale[0]["text"]
    preview = await send(22, "AT", reply=alias[0])
    done = await tap(send, 22, preview, "Submit for approval")
    assert "waiting" in done[0]["text"]
    assert done[0]["message_id"] == start[0]["message_id"]
    repeated = await tap(send, 22, preview, "Submit for approval")
    assert "out of date" in repeated[0]["text"]
    return done


async def review_card(send, name):
    admin = await send(11, "/admin")
    queue = await tap(send, 11, admin, "Registration requests")
    return await tap(send, 11, queue, name)


async def test_event_menu_and_limited_rsvp_reuse_the_event_card(api, telegram):
    send, _ = telegram
    owner = await login(api, 11)
    await create(api, owner)
    menu = await send(11, "/events")
    events = await tap(send, 11, menu, "Training")
    card = await tap(send, 11, events, "Tuesday 1 Jan 10am · Training")
    prompt = await tap(send, 11, card, "Limited (0.5)")
    assert prompt[1].force_reply
    saved = await send(11, "Light drills only", reply=prompt[0])
    assert "1 attending (1 limited)" in saved[0]["text"]
    assert "Your RSVP: Limited (0.5) · Light drills only" in saved[0]["text"]
    assert button(card, "No") != button(saved, "No")
    changed = await tap(send, 11, saved, "No")
    assert "Your RSVP: No" in changed[0]["text"]
    back = await tap(send, 11, changed, "Back to events")
    assert back[0]["text"] == menu[0]["text"]
    assert all(
        result[0]["message_id"] == menu[0]["message_id"]
        for result in (events, card, saved, changed, back)
    )
    assert prompt[0]["message_id"] != menu[0]["message_id"]


@pytest.mark.parametrize("decision", ["Confirm", "Discard"])
async def test_chat_draft_decision_replaces_its_buttons(
    api, telegram, monkeypatch, decision
):
    send, _ = telegram
    owner = await login(api, 11)
    await create(api, owner)
    tool = dict(
        name="draft_rsvps",
        arguments=json.dumps(dict(items=[dict(entry=1, answer="no")])),
    )
    monkeypatch.setattr(
        hybrid,
        "complete",
        AsyncMock(return_value=dict(tool_calls=[dict(id="1", function=tool)])),
    )
    draft = await send(11, "Can't make training")
    result = await tap(send, 11, draft, decision)
    assert result[0]["message_id"] == draft[0]["message_id"]
    assert result[1] is None
    assert bool((await state(api, owner)).json()["replies"]) == (decision == "Confirm")


async def test_old_registration_draft_requires_a_typed_name(api, telegram):
    send, _ = telegram
    await login(api, 22)
    async with api.db.transaction() as tx:
        await tx.run(
            """INSERT INTO guided_flows(player,token,step,data)
               SELECT id,'old-token','preview',? FROM players WHERE tg=22""",
            '{"name":"Player 22","gender":"Female","aliases":["Alex"]}',
        )
    blocked = await send(22, "reg:submit:old-token", callback=True)
    assert "Enter your full name" in blocked[0]["text"]
    status = await send(22, "/register")
    prompt = await tap(send, 22, status, "Continue registration")
    assert prompt[1].force_reply
    preview = await send(22, "anne-marie McDonald", reply=prompt[0])
    assert "Display name: Anne-Marie McDonald" in preview[0]["text"]
    assert "Aliases: Alex" in preview[0]["text"]
    assert "Gender: Female" in preview[0]["text"]
    assert "waiting" in (await tap(send, 22, preview, "Submit for approval"))[0]["text"]


async def test_registration_approval_and_ai_routing(api, telegram, monkeypatch):
    send, sent = telegram
    model = AsyncMock(return_value={"content": "AI reply"})
    monkeypatch.setattr(hybrid, "complete", model)
    waiting = await submit(send)
    applicant = await login(api, 22)
    assert (await state(api, applicant)).status_code == 403
    assert "only available" in (await send(22, "/admin"))[0]["text"]
    assert "only available" in (await send(22, "reg:queue:0", callback=True))[0]["text"]

    card = await review_card(send, "Ash Tan")
    assert "Aliases: AT" in card[0]["text"] and "Telegram ID: 22" in card[0]["text"]
    assert "Gender: Female" in card[0]["text"]
    review_prompt = await tap(send, 11, card, "Request changes")
    assert review_prompt[1].force_reply
    assert (await send(11, "Who's coming Saturday?"))[0]["text"] == "AI reply"
    model.assert_awaited_once()

    edit = await tap(send, 22, waiting, "Edit registration")
    name = await tap(send, 22, edit, "Edit name")
    edit = await send(22, "ashley TAN", reply=name[0])
    gender = await tap(send, 22, edit, "Change gender")
    edit = await tap(send, 22, gender, "Male")
    await tap(send, 22, edit, "Submit for approval")

    latest = await tap(send, 11, card, "Approve")
    assert "latest submission" in latest[0]["text"]
    assert "Ashley Tan" in latest[0]["text"]
    assert "Gender: Male" in latest[0]["text"]
    assert (await state(api, applicant)).status_code == 403
    assert (
        "changed"
        in (await send(11, "An outdated review", reply=review_prompt[0]))[0]["text"]
    )
    model.assert_awaited_once()

    approved = await tap(send, 11, latest, "Approve")
    assert approved[0]["text"] == "Approved Ashley Tan."
    assert approved[0]["message_id"] == card[0]["message_id"]
    assert [(msg["chat"]["id"], "approved" in msg["text"]) for msg, _ in sent] == [
        (22, True),
        (11, False),
    ]
    data = (await state(api, applicant)).json()
    player = next(p for p in data["players"] if p["id"] == data["me"])
    assert data["role"] == "member" and player["name"] == "Ashley Tan"
    assert player["gender"] == "Male"
    assert unique(data["players"], " at ")["id"] == player["id"]
    with pytest.raises(Problem, match="full name"):
        unique([player, dict(id=999, name="Other Player", aliases=["AT"])], "AT")
    assert "changed" in (await tap(send, 11, latest, "Approve"))[0]["text"]
    assert len(sent) == 1


async def test_existing_registration_requires_gender_before_approval(api, telegram):
    send, _ = telegram
    applicant = await login(api, 22)
    await submitted_registration(api, 22, "Ash Tan")
    async with api.db.transaction() as tx:
        await tx.run("UPDATE registrations SET gender=NULL,aliases='[\"AT\"]'")

    card = await review_card(send, "Ash Tan")
    assert "choose Male or Female and resubmit" in card[0]["text"]
    with pytest.raises(StopIteration):
        button(card, "Approve")
    owner = await login(api, 11)
    player = next(
        p for p in (await state(api, owner)).json()["players"] if p["telegram_id"] == 22
    )
    approval = await act(
        api,
        owner,
        "player",
        id=player["id"],
        version=player["version"],
        role="member",
        name=player["name"],
        gender="Female",
        active=True,
        groups=[],
    )
    assert approval.status_code == 409
    status = await send(22, "/register")
    assert "resubmit" in status[0]["text"]
    gender = await tap(send, 22, status, "Edit registration")
    preview = await tap(send, 22, gender, "Female")
    assert "Aliases: AT" in preview[0]["text"]
    await tap(send, 22, preview, "Submit for approval")
    card = await review_card(send, "Ash Tan")
    await tap(send, 11, card, "Approve")
    data = (await state(api, applicant)).json()
    assert (
        next(p for p in data["players"] if p["id"] == data["me"])["gender"] == "Female"
    )


async def test_registration_return_decline_and_guest_bypass(api, telegram):
    send, sent = telegram
    await submit(send)
    card = await review_card(send, "Ash Tan")
    prompt = await tap(send, 11, card, "Request changes")
    note = await send(11, "Please use your full name", reply=prompt[0])
    assert len(sent) == 1
    await tap(send, 11, note, "Send request")
    assert sent[0][0]["chat"]["id"] == 22
    assert "Please use your full name" in (await send(22, "/register"))[0]["text"]

    edit = await tap(send, 22, await send(22, "/register"), "Edit registration")
    await tap(send, 22, edit, "Submit for approval")
    card = await review_card(send, "Ash Tan")
    confirm = await tap(send, 11, card, "Decline")
    await tap(send, 11, confirm, "Confirm decline")
    assert sent[0][0]["chat"]["id"] == 22
    assert "declined" in (await send(22, "/register"))[0]["text"]

    owner, guest = await login(api, 11), await login(api, 33)
    event = await create(api, owner)
    code = (await act(api, owner, "invite", event=event, version=1)).json()["code"]
    assert "You’re in" in (await send(33, f"/join {code}"))[0]["text"]
    view = (await state(api, guest)).json()
    assert view["role"] == "guest" and not view["players"]
    assert len(view["events"]) == 1


async def test_owner_manages_admins_in_chat(api, telegram):
    send, _ = telegram
    await submit(send)
    card = await review_card(send, "Ash Tan")
    await tap(send, 11, card, "Approve")
    owner, member = [await login(api, tg) for tg in (11, 22)]
    assert (await act(api, owner, "group", name="Juniors")).is_success
    view = (await state(api, owner)).json()
    player = next(p for p in view["players"] if p["telegram_id"] == 22)
    group_id = next(g["id"] for g in view["groups"] if g["name"] == "Juniors")
    assert (
        await act(
            api,
            owner,
            "player",
            id=player["id"],
            version=player["version"],
            role="member",
            name=player["name"],
            gender="Male",
            active=False,
            groups=[group_id],
        )
    ).is_success

    menu = await send(11, "/admin")
    roles = await tap(send, 11, menu, "Manage admins")
    eligible = await tap(send, 11, roles, "Grant admin access")
    grant = await tap(send, 11, eligible, "Ash Tan")
    assert "Telegram ID: 22" in grant[0]["text"]
    assert "member → admin" in grant[0]["text"]
    assert (await state(api, member)).json()["role"] == "member"
    assert "only available" in (await tap(send, 22, grant, "Confirm"))[0]["text"]
    granted = await tap(send, 11, grant, "Confirm")
    assert "now a team admin" in granted[0]["text"]
    assert granted[0]["message_id"] == menu[0]["message_id"]
    assert [[item.text for item in row] for row in granted[1].inline_keyboard] == [
        ["Manage admins"]
    ]
    stale = await tap(send, 11, grant, "Confirm")
    assert "details changed" in stale[0]["text"]
    assert stale[0]["message_id"] != granted[0]["message_id"]

    delegated = await send(22, "/admin")
    assert button(delegated, "Registration requests")
    assert button(delegated, "Manage players")
    for label in ("Announcement group", "Reminder settings", "Reminder history"):
        assert button(delegated, label)
    assert len(delegated[1].inline_keyboard) == 5
    assert (
        "Only the configured owner"
        in (await tap(send, 22, menu, "Manage admins"))[0]["text"]
    )

    current_admins = await tap(send, 11, roles, "Remove admin access")
    remove = await tap(send, 11, current_admins, "Ash Tan")
    assert "admin → member" in remove[0]["text"]
    assert (
        "Only the configured owner"
        in (await tap(send, 22, remove, "Confirm"))[0]["text"]
    )
    owner_id = view["me"]
    owner_version = next(p["version"] for p in view["players"] if p["id"] == owner_id)
    assert (
        "details changed"
        in (
            await send(
                11, f"admin:confirm:admin:{owner_id}:{owner_version}", callback=True
            )
        )[0]["text"]
    )
    assert "now a team member" in (await tap(send, 11, remove, "Confirm"))[0]["text"]
    latest = (await state(api, member)).json()
    current = next(p for p in latest["players"] if p["id"] == latest["me"])
    assert latest["role"] == "member"
    assert current["groups"] == [group_id]
    assert current["gender"] == "Male" and not current["active"]
    assert current["aliases"] == ["AT"]
    assert "only available" in (await send(22, "/admin"))[0]["text"]


async def test_profile_edits_in_chat_and_roster(api, telegram):
    send, sent = telegram
    owner, member = [await login(api, tg) for tg in (11, 22)]
    denied = await send(22, "/settings")
    assert "approved team members" in denied[0]["text"]
    async with api.db.transaction() as tx:
        await tx.run(
            "UPDATE players SET role='member',registration_required=0 WHERE tg=22"
        )

    settings = await send(22, "/settings")
    assert "Your saved profile" in settings[0]["text"]
    prompt = await tap(send, 22, settings, "Edit name")
    draft = await send(22, "Alex Kim", reply=prompt[0])
    prompt = await tap(send, 22, draft, "Add alias")
    draft = await send(22, "Ace", reply=prompt[0])
    gender = await tap(send, 22, draft, "Change gender")
    draft = await tap(send, 22, gender, "Male")
    assert "Unsaved changes" in draft[0]["text"]
    assert "Gender: Male" in draft[0]["text"]
    view = (await state(api, member)).json()
    own = next(p for p in view["players"] if p["id"] == view["me"])
    assert own["gender"] == "Unspecified"
    receipt = await tap(send, 22, draft, "Save changes")
    assert "Your profile was saved." in receipt[0]["text"]
    assert receipt[0]["message_id"] == settings[0]["message_id"]
    assert "Gender: Male" in receipt[0]["text"]
    assert [msg["chat"]["id"] for msg, _ in sent] == [22]

    # Leave a member's change open while the admin edits the same profile.
    settings = await send(22, "/settings")
    prompt = await tap(send, 22, settings, "Edit name")
    stale = await send(22, "Stale name", reply=prompt[0])
    admin = await send(11, "/admin")
    denied = await tap(send, 22, admin, "Manage players")
    assert "Only team admins" in denied[0]["text"]
    search = await tap(send, 11, admin, "Manage players")
    results = await send(11, "ace", reply=search[0])
    assert results[0]["message_id"] == admin[0]["message_id"]
    denied = await tap(send, 22, results, "Alex Kim · 22")
    assert "expired" in denied[0]["text"]
    draft = await tap(send, 11, results, "Alex Kim · 22")
    aliases = await tap(send, 11, draft, "Remove alias")
    draft = await tap(send, 11, aliases, "Ace")
    gender = await tap(send, 11, draft, "Change gender")
    draft = await tap(send, 11, gender, "Female")
    assert "Telegram ID: 22" in draft[0]["text"]
    receipt = await tap(send, 11, draft, "Save changes")
    assert "Player profile saved." in receipt[0]["text"]
    assert receipt[0]["message_id"] == admin[0]["message_id"]
    assert "Gender: Female" in receipt[0]["text"]
    assert sent[0][0]["chat"]["id"] == 22
    assert "admin updated" in sent[0][0]["text"]
    assert "Save failed" in (await tap(send, 22, stale, "Save changes"))[0]["text"]

    view = (await state(api, member)).json()
    own = next(p for p in view["players"] if p["id"] == view["me"])
    assert (own["name"], own["aliases"], own["gender"]) == ("Alex Kim", [], "Female")
    fields = dict(
        id=own["id"],
        version=own["version"],
        name=own["name"],
        role="member",
        active=True,
        groups=[],
        aliases=["AK"],
    )
    assert (
        await act(api, owner, "player", **fields, gender="Other")
    ).status_code == 422
    assert (await act(api, owner, "player", **fields, gender="Female")).is_success
    assert "Aliases: AK" in (await send(22, "/settings"))[0]["text"]
    async with api.db.transaction() as tx:
        audits = await tx.rows(
            "SELECT actor,subject FROM audit WHERE action='profile_updated' ORDER BY rowid"
        )
    assert [row["actor"] for row in audits] == [own["id"], 1, 1]
    assert all(row["subject"] == own["id"] for row in audits)


async def test_personality_profile_draft_and_persistence(
    api, telegram, synthetic_voice, monkeypatch
):
    from alliance.personalities import PERSONALITIES

    send, _ = telegram
    owner = await login(api, 11)
    before = (await state(api, owner)).json()
    menu = await send(11, "/settings")
    name = await tap(send, 11, menu, "Edit name")
    draft = await send(11, "Alex Kim", reply=name[0])
    menu = await tap(send, 11, draft, "Bot personality")
    assert button(menu, "✓ Default").endswith(":default")
    draft = await tap(send, 11, menu, "Test")
    assert "Selected Test" in draft[0]["text"] and "Alex Kim" in draft[0]["text"]
    assert (await state(api, owner)).json() == before
    await api.db.engine.dispose()
    assert button(await send(11, "/personality"), "✓ Test") == "personality:test"
    name = await tap(send, 11, draft, "Edit name")
    assert "Test name prompt" in name[0]["text"]
    draft = await send(11, "Alex Kim", reply=name[0])
    assert "Alex Kim" in (await tap(send, 11, draft, "Save changes"))[0]["text"]
    assert (await send(11, "/admin"))[0]["text"] == "Test admin"
    monkeypatch.delitem(PERSONALITIES, "test")
    assert (await send(11, "/admin"))[0]["text"] == "Alliance admin"
    assert (
        "unavailable" in (await send(11, "personality:test", callback=True))[0]["text"]
    )


async def test_personality_guest_registration_and_admin_notification(
    api, telegram, synthetic_voice
):
    send, sent = telegram
    assert "guest invitation" in (await send(22, "/personality"))[0]["text"]
    async with api.db.transaction() as tx:
        await tx.run("UPDATE players SET role='guest' WHERE tg=22")
    await tap(send, 22, await send(22, "/personality"), "Test")
    assert (await send(22, "/events"))[0]["text"] == "Test category"
    prompt = await tap(send, 22, await send(22, "/register"), "Register")
    assert "Test registration prompt" in prompt[0]["text"]
    gender = await send(22, "Ash Tan", reply=prompt[0])
    preview = await tap(send, 22, gender, "Female")
    await tap(send, 22, preview, "Submit for approval")
    admin = await send(11, "/admin")
    assert admin[0]["text"] == "Alliance admin"
    queue = await tap(send, 11, admin, "Registration requests")
    applicant = await tap(send, 11, queue, "Ash Tan")
    await tap(send, 11, applicant, "Approve")
    assert sent[0][0]["text"] == "Test approval. Open /events."
    search = await tap(send, 11, admin, "Manage players")
    results = await send(11, "Ash", reply=search[0])
    edit = await tap(send, 11, results, "Ash Tan · 22")
    assert all(
        b.text != "Bot personality" for row in edit[1].inline_keyboard for b in row
    )
    forged = button(edit, "Edit name").replace(":name:", ":personality:")
    assert "expired" in (await send(11, forged, callback=True))[0]["text"]
    gender = await tap(send, 11, edit, "Change gender")
    draft = await tap(send, 11, gender, "Male")
    await tap(send, 11, draft, "Save changes")
    assert sent[0][0]["text"].startswith("Test edit.")


async def test_personality_preserves_pending_chat_and_guided_rsvp(
    api, telegram, synthetic_voice, monkeypatch
):
    send, _ = telegram
    event = await create(api, await login(api, 11))
    prompts = []

    async def model(cfg, messages, options):
        prompts.append(messages)
        return dict(
            tool_calls=[
                dict(
                    function=dict(
                        name="draft_rsvps",
                        arguments=json.dumps(
                            {"items": [{"entry": 1, "answer": "yes"}]}
                        ),
                    )
                )
            ]
        )

    monkeypatch.setattr(hybrid, "complete", model)
    preview = await send(11, "Yes to training")
    async with api.db.transaction() as tx:
        before = await tx.one("SELECT * FROM recent")
    await tap(send, 11, await send(11, "/personality"), "Test")
    async with api.db.transaction() as tx:
        assert await tx.one("SELECT * FROM recent") == before
    receipt = await tap(send, 11, preview, "Confirm")
    assert "Test receipt Yes" in receipt[0]["text"]
    preview = await send(11, "Yes again")
    assert synthetic_voice.instructions in prompts[-1][0]["content"]
    assert synthetic_voice.instructions not in prompts[0][0]["content"]
    assert "Tap Accept" in preview[0]["text"]
    assert button(preview, "Accept").startswith("confirm:")
    detail = await send(11, f"show:{event}", callback=True)
    prompt = await tap(send, 11, detail, "Test limited")
    assert "Test remark prompt" in prompt[0]["text"]
    saved = await send(11, "Bring {kit}", reply=prompt[0])
    assert "Test receipt Limited (0.5)" in saved[0]["text"]
    assert "Bring {kit}" in saved[0]["text"]


@pytest.mark.parametrize(
    "identifier,label,category,receipt",
    [
        ("ragebait", "😈 Ragebait", "warm-up", "history books"),
        ("excessive_emojis", "🤩 Excessive Emojis", "🥁🥁🥁", "💾✅✨"),
        ("sg_xmm", "🎀 SG XMM", "looking for ah", "okieee"),
        ("nonchalant", "🗿 Nonchalant", "which kind", "Yes · Training"),
        (
            "gaslighter",
            "🤨 Gaslighter",
            "which category",
            "u then update attendance la",
        ),
    ],
)
async def test_builtin_personalities(
    api, telegram, monkeypatch, identifier, label, category, receipt
):
    from alliance.personalities import resolve

    send, _ = telegram
    event = await create(api, await login(api, 11))
    chooser = await send(11, "/personality")
    assert button(chooser, label) == f"personality:{identifier}"
    assert label in (await tap(send, 11, chooser, label))[0]["text"]
    assert category in (await send(11, "/events"))[0]["text"]
    detail = await send(11, f"show:{event}", callback=True)
    saved = await tap(send, 11, detail, "Yes")
    assert all(part in saved[0]["text"] for part in (receipt, "Training", "Yes"))

    model = AsyncMock(return_value={"content": "hello"})
    monkeypatch.setattr(hybrid, "complete", model)
    await send(11, "hi")
    assert resolve(identifier).instructions in model.await_args.args[1][0]["content"]
    chooser = await send(11, "/personality")
    assert button(chooser, "✓ " + label) == f"personality:{identifier}"
    await tap(send, 11, chooser, "Default")
    assert (await send(11, "/events"))[0]["text"] == "Choose an event category."


@pytest.mark.parametrize("label", ["🗿 Nonchalant", "🤨 Gaslighter"])
async def test_dry_voices_confirm_rsvp(api, telegram, monkeypatch, label):
    send, _ = telegram
    event = await create(api, await login(api, 11))
    await tap(send, 11, await send(11, "/personality"), label)
    model = AsyncMock(
        return_value=dict(
            tool_calls=[
                dict(
                    function=dict(
                        name="draft_rsvps",
                        arguments=json.dumps(
                            {"items": [{"entry": 1, "answer": "yes"}]}
                        ),
                    )
                )
            ]
        )
    )
    monkeypatch.setattr(hybrid, "complete", model)
    draft = await send(11, "Yes to training")
    assert "Confirm" in draft[0]["text"] and "Yes" in draft[0]["text"]
    async with api.db.transaction() as tx:
        assert not await tx.one("SELECT answer FROM rsvps WHERE event=?", event)
    result = (await tap(send, 11, draft, "Confirm"))[0]["text"]
    if label == "🗿 Nonchalant":
        assert result == "ok cool"
    else:
        assert "u then update attendance la" in result and "Yes" in result
    async with api.db.transaction() as tx:
        assert await tx.one("SELECT answer FROM rsvps WHERE event=?", event) == {
            "answer": "yes"
        }
    assert "expired" in (await tap(send, 11, draft, "Confirm"))[0]["text"]
