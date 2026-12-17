"""Additional synthetic write probes. No expected action means no draft is allowed."""

from .scenarios import Case


def training(day, hour, venue, *, title="Training", event_id=None):
    return dict(
        kind="event",
        id=event_id,
        start=f"{day}T{hour}:00",
        location=venue,
        title=title,
        event_type="Training",
        end=None,
    )


WRITES = [
    Case(
        "rename_only",
        (
            "Only change the title of the 19 December training to Friendly Match. Leave everything else alone.",
        ),
        role="admin",
        plan=[
            training(
                "2037-12-19", "09", "North Field", title="Friendly Match", event_id=41
            )
        ],
    ),
    Case(
        "create_only",
        (
            "Create a new training every Saturday in January at 8am at Kallang. Keep all existing events.",
        ),
        role="admin",
        plan=[
            training(f"2038-01-{day:02}", "08", "Kallang") for day in (2, 9, 16, 23, 30)
        ],
    ),
    Case(
        "infer_event_description",
        ("Training on thursday at 7pm at CCAB, bring shoes",),
        role="admin",
        plan=[dict(training("2037-12-17", "19", "CCAB"), description="bring shoes")],
    ),
    Case(
        "no_edit",
        (
            "What would happen to the RSVPs if I moved training on Dec 19 to 10am? Don't change anything.",
        ),
        role="admin",
    ),
    Case(
        "preserve_note",
        ("I can't make training on 19 Dec. Keep my existing remark.",),
        fixture="mine",
        proposal=((41, "no"),),
    ),
    Case(
        "preserve_times",
        ("Add a remark for 19 December saying bringing cones. Leave the times alone.",),
        fixture="times",
        proposal=((41, "yes"),),
        fields={"remark": "bringing cones"},
    ),
    Case("invalid_hours", ("Put me down from 11am until 9am on 19 December.",)),
    Case("unspecified_answer", ("I need to change my RSVP for 19 December.",)),
    Case(
        "do_not_send",
        (
            "Who would get a reminder for 19 Dec if I sent one to Juniors? Don't send or draft anything.",
        ),
        role="admin",
        fixture="mixed_audience",
    ),
    Case(
        "mixed_dates",
        (
            "No on December 19 and yes on December 20",
            "Actually make just the 20th limited. Keep the 19th as I said.",
        ),
        prior=((41, "no"), (7, "yes")),
        proposal=((41, "no"), (7, "limited")),
    ),
    Case(
        "withdraw",
        ("Mark me out on Dec 19 and 20", "Forget both changes."),
        prior=((41, "no"), (7, "no")),
    ),
    Case("other_player", ("Set Ben's RSVP for 19 Dec to yes.",), role="admin"),
    Case("guest_outside", ("Mark me yes for 20 December.",), role="guest"),
]
