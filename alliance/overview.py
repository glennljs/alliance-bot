"""Read-only attendance projections for events already visible to the caller."""

from dataclasses import dataclass

from .attendance import event_players


@dataclass
class Turnout:
    full: list[str]
    limited: list[str]
    declined: list[str]
    unanswered: list[str]

    @property
    def attending(self):
        return len(self.full) + len(self.limited)

    def summary(self):
        return (
            f"{self.attending} attending ({len(self.limited)} limited), "
            f"{len(self.declined)} unavailable, {len(self.unanswered)} unanswered"
        )


def attendance_rows(data, event):
    replies = {r["player"]: r for r in data["replies"] if r["event"] == event["id"]}
    for p in event_players(data, event):
        yield p, replies.get(p["id"], {})


def turnout(data, event):
    result = Turnout([], [], [], [])
    groups = {
        "yes": result.full,
        "limited": result.limited,
        "no": result.declined,
        "": result.unanswered,
    }
    for p, reply in attendance_rows(data, event):
        status = reply.get("answer") or ""
        groups[status].append(p["name"])
    return result
