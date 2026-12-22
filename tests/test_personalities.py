import asyncio

import pytest

from alliance.personalities import (
    DEFAULT,
    PERSONALITIES,
    Personality,
    copy_text,
    registry,
    render,
    resolve,
    using,
)


def test_registry_and_fallback():
    voice = Personality(
        "sample", "Sample", "Test instructions", examples=DEFAULT.examples
    )
    assert registry(DEFAULT, voice)["sample"] == voice
    assert resolve(None) is resolve("retired") is DEFAULT
    assert (
        render(voice, "rsvp.saved", event="{literal}", answer="Yes")
        == "Your RSVP for {literal} is set to Yes."
    )
    with pytest.raises(ValueError):
        registry(DEFAULT, voice, voice)


@pytest.mark.parametrize(
    "key,template",
    [
        ("rsvp.saved", "{event}"),
        ("rsvp.saved", "{answer} {event.__class__}"),
        ("rsvp.saved", "{answer} {event} {extra}"),
        ("general.joined", "Open /admin"),
        ("general.typo", "Unknown"),
    ],
)
def test_invalid_override(key, template):
    with pytest.raises(ValueError):
        registry(
            DEFAULT,
            Personality(
                "test", "Test", "Test", {key: template}, examples=DEFAULT.examples
            ),
        )


async def test_concurrent_styles_are_isolated(synthetic_voice):
    async def read(style):
        with using(style):
            await asyncio.sleep(0)
            return copy_text("admin.title")

    assert await asyncio.gather(read(synthetic_voice), read(DEFAULT)) == [
        "Test admin",
        "Alliance admin",
    ]
    assert copy_text("admin.title") == "Alliance admin"


def test_sg_xmm_event_preview_and_receipts():
    from alliance.conversation import confirmation
    from alliance.drafts import build

    event = dict(
        title="End Year Event",
        start="2026-12-31T19:00",
        location="MBS",
        event_type="Training",
    )
    with using(resolve("sg_xmm")):
        draft = build(
            {"role": "admin", "events": []},
            "2026-12-22T23:58",
            "draft_new_events",
            [event],
        )
        assert "add this one ah?" in draft["preview"]
        assert "MBS" in draft["preview"] and "tap Confirm" in draft["preview"]
        assert (
            confirmation({}, {}, draft["actions"])
            == "doneee 💅 added End Year Event on Thursday 31 Dec 7pm alr"
        )
        assert "cancelled End Year Event" in confirmation(
            {}, {1: event}, [{"kind": "cancel", "event": 1}]
        )
        assert "added 2 events alr" in confirmation({}, {}, draft["actions"] * 2)
    assert (
        confirmation({}, {}, draft["actions"])
        == "Added End Year Event on Thursday 31 Dec 7pm."
    )


@pytest.mark.parametrize("bad", [None, "   "])
def test_voice_examples_required(bad):
    examples = DEFAULT.examples.copy()
    if bad is None:
        del examples["greeting"]
    else:
        examples["greeting"] = bad
    with pytest.raises(ValueError, match="greeting"):
        registry(
            DEFAULT, Personality("sample", "Sample", "Sample voice", examples=examples)
        )


@pytest.mark.parametrize("voice", PERSONALITIES.values(), ids=list(PERSONALITIES))
async def test_every_voice_reaches_model_after_switch(voice):
    from alliance import hybrid

    data = dict(role="guest", timezone="Asia/Singapore", events=[])
    history = [
        dict(role="user", content="hi"),
        dict(role="assistant", content="Earlier reply"),
    ]

    async def send(messages, options):
        prompt = messages[0]["content"]
        assert prompt.startswith(hybrid.CORE_PROMPT)
        assert voice.instructions in prompt
        assert all(reply in prompt for reply in voice.examples.values())
        assert messages[-3:-1] == history
        assert options == hybrid.tools("guest", None)
        return {"content": "reply"}

    await hybrid.turn(
        data, "2026-12-22T12:00", "thanks", history, None, send, personality=voice
    )


@pytest.mark.parametrize("voice", PERSONALITIES.values(), ids=list(PERSONALITIES))
def test_shipped_voices_cover_common_fixed_messages(voice):
    common = {
        "profile.personality_saved",
        "events.choose_category",
        "drafts.add",
        "drafts.confirm_hint",
        "events.receipt",
        "events.batch",
        "rsvp.saved",
        "reminders.automatic",
        "errors.which_event",
    }
    assert not common.difference(voice.templates)
