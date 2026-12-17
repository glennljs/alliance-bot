"""Hand-authored examples. Expectations refer only to the public answer and durable effects."""

from dataclasses import dataclass, field

from .catalogue import catalogue


@dataclass(frozen=True)
class Case:
    key: str
    questions: tuple[str, ...]
    ids: tuple[int, ...] = ()
    names: tuple[str, ...] | None = None
    contains: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()
    proposal: tuple[tuple[int, str], ...] = ()
    role: str = "member"
    split: str = "dev"
    prior: tuple = ()
    fields: dict = field(default_factory=dict)
    plan: list | None = None
    prior_plan: list | None = None
    retain: bool = False
    fixture: str = ""


STORIES = catalogue(Case)

EXTRA = [
    Case(
        "missing_training_date",
        ("Show me attendance for this Friday’s training",),
        names=(),
        contains=(
            "no training",
            "18 Dec|December 18|12-18",
            "19 Dec|December 19|12-19",
            "did you mean",
        ),
        excludes=(r"\b\d+ (?:attending|yes|limited|unanswered)\b",),
    ),
    Case(
        "earlier_scrim",
        ("What time did I put for leaving?",),
        (41,),
        fixture="earlier_scrim",
    ),
    Case(
        "explicit_scrim",
        ("What departure time did I record for the next Scrim?",),
        (93,),
    ),
    Case(
        "my_guest",
        ("What did I RSVP for Saturday?",),
        (41,),
        (),
        ("You · Attending in full",),
        role="guest",
    ),
    Case(
        "my_missing",
        ("What arrival time did I give for Saturday?",),
        (41,),
        (),
        ("No arrival provided",),
    ),
    Case(
        "my_follow",
        ("List all upcoming trainings.", "What did I put for the third one?"),
        (22,),
        (),
        ("You · Unanswered",),
    ),
    Case(
        "my_next_yes",
        ("When is the next training I marked as a full yes?",),
        (7,),
        (),
        ("20 Dec", "You · Attending in full"),
        fixture="limited",
    ),
    Case(
        "guest_note",
        ("What remark did Ben leave for Saturday?",),
        (),
        (),
        ("Guests can see only",),
        role="guest",
        fixture="notes",
    ),
    Case(
        "unknown_player",
        ("Is Morgan joining training?",),
        (),
        (),
        ("couldn't find Morgan",),
    ),
    Case(
        "player_follow",
        ("List all upcoming trainings.", "Is Ben going to the second one?"),
        (7,),
        ("Ben",),
        ("Ben · Attending in full",),
    ),
    Case(
        "later_joint",
        ("When are Ben and I next going to training together?",),
        (7,),
        ("Ben",),
        ("20 Dec", "You · Attending in full"),
        fixture="declined",
    ),
    Case(
        "both_yes",
        ("Who has indicated yes for both trainings this week",),
        (41, 7),
        contains=("at every event",),
    ),
    Case(
        "both_attendance",
        ("Give me the attendance for both trainings this week",),
        (41, 7),
        contains=(
            r"Saturday 19 Dec 9am · 4 attending\b",
            r"Sunday 20 Dec 2pm · 3 attending\b",
        ),
    ),
    Case(
        "guest",
        ("Can list all upcoming events?",),
        (41,),
        contains=("19 Dec",),
        role="guest",
    ),
    Case("type", ("When's our next scrim ah?",), (93,), contains=("23 Dec",)),
    Case(
        "ordinal",
        ("List every upcoming training.", "Where is the third one?"),
        (22,),
        contains=("West Park",),
    ),
    Case(
        "range",
        ("Any trainings from Dec 18 through Dec 27 inclusive?",),
        (41, 7, 22),
        contains=("19 Dec", "20 Dec", "26 Dec"),
    ),
    Case(
        "empty",
        ("When is the next practice?",),
        (),
        contains=("no matching",),
        fixture="empty",
    ),
    Case(
        "cancelled",
        ("Is training on 15 December cancelled?",),
        (83,),
        contains=("cancelled",),
    ),
    Case(
        "scope",
        ("Show all events scheduled in December.",),
        (41, 7, 93, 22),
        contains=("Scrimmage",),
    ),
    Case(
        "unrelated",
        ("Put me down for training on Saturday",),
        proposal=((41, "yes"),),
    ),
    Case("short", ("Sunday headcount?",), (7,), contains=("3 attending",)),
    Case(
        "guest_count",
        ("How many are coming?",),
        (41,),
        role="guest",
        contains=("4 attending",),
    ),
    Case(
        "guest_private",
        ("How many still haven't replied?",),
        (41,),
        role="guest",
        contains=("only",),
        excludes=("[0-9]",),
    ),
    Case(
        "changed",
        ("How many people confirmed for the next practice?",),
        (41,),
        fixture="declined",
        contains=("3 attending",),
    ),
    Case(
        "changed_rate",
        ("What's the turnout percentage?",),
        (41,),
        fixture="declined",
        contains=("50.0%",),
    ),
    Case(
        "timing",
        ("How many players should be there by 9:15am?",),
        (41,),
        fixture="times",
        contains=("2 expected at 09:15",),
    ),
    Case(
        "met",
        ("Enough players for at least 4?",),
        (41,),
        contains=("4 attending", "met"),
    ),
    Case(
        "follow",
        ("List all upcoming trainings.", "How many are coming to the second one?"),
        (7,),
        contains=("3 attending",),
    ),
    Case(
        "guest_names",
        ("Who's joining us for practice?",),
        (41,),
        ("Alex", "Ben", "Daniel Koh", "Jay"),
        role="guest",
    ),
    Case(
        "guest_absent",
        ("Which players are unavailable?",),
        (41,),
        (),
        ("only",),
        role="guest",
    ),
    Case(
        "names_cutoff",
        ("Who will be there at 9:30am on Saturday?",),
        (41,),
        ("Alex", "Daniel Koh", "Jay"),
        ("09:30",),
        fixture="times",
    ),
    Case(
        "names_follow",
        ("List all upcoming trainings.", "Who's coming for the second one?"),
        (7,),
        ("Alex", "Ben", "Daniel Tan"),
    ),
]
