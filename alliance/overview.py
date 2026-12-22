"""Read-only attendance projections for events already visible to the caller."""

from dataclasses import dataclass

from .attendance import event_players
from .personalities import copy_text
from .player_profile import GENDERS


@dataclass
class Turnout:
    attending_by_gender: dict[str, list[str]]
    limited: int
    declined: list[str]
    unanswered: list[str]

    @property
    def attending(self):
        return sum(len(names) for names in self.attending_by_gender.values())

    def summary(self):
        return copy_text(
            "events.summary",
            attending=self.attending,
            limited=self.limited,
            unavailable=len(self.declined),
            unanswered=len(self.unanswered),
        )


def attendance_rows(data, event):
    replies = {r["player"]: r for r in data["replies"] if r["event"] == event["id"]}
    for p in event_players(data, event):
        yield p, replies.get(p["id"], {})


def turnout(data, event):
    attending = {gender: [] for gender in (*GENDERS, "Unspecified")}
    result = Turnout(attending, 0, [], [])
    for p, reply in attendance_rows(data, event):
        status = reply.get("answer")
        name = p["name"]
        if status in ("yes", "limited"):
            gender = p.get("gender")
            if status == "limited":
                result.limited += 1
                remark = " ".join((reply.get("remark") or "").split())
                name += f" ({remark or 'limited'})"
            attending.get(gender, attending["Unspecified"]).append(name)
        elif status == "no":
            result.declined.append(name)
        else:
            result.unanswered.append(name)
    return result
