"""Build reviewed, actor-bound changes from the visible snapshot. No model has a commit tool."""

from datetime import datetime, timedelta
from typing import Literal

from pydantic import Field

from .attendance import Event, EventDescription, Reply
from .core import allowed, require
from .overview import attendance_rows
from .personalities import copy_text
from .player_profile import name_key
from .roster import Command, Group, Invite, Label, Revoke, SavePlayer


class Vote(Command):
    entry: int
    answer: Literal["yes", "limited", "no", "clear"] | None = None
    timing: Literal["arrival", "departure", "range"] | None = None
    arrival: str | None = None
    departure: str | None = None
    remark: str | None = None
    minutes_late: int | None = Field(default=None, ge=0, le=1439)


class Create(Command):
    start: str
    location: Label
    title: Label | None = None
    event_type: Literal["Training", "Scrim", "Tournament", "Cohesion"] = "Training"
    end: str | None = None
    description: EventDescription | None = None


class Rename(Command):
    entry: int
    title: Label


class Edit(Command):
    entry: int
    location: Label | None = None
    start: str | None = None
    end: str | None = None
    event_type: Literal["Training", "Scrim", "Tournament", "Cohesion"] | None = None
    description: EventDescription | None = None


class Status(Command):
    entry: int
    action: Literal["cancel", "restore"]


EVENT_TOOLS = {
    "draft_new_events": Create,
    "draft_renames": Rename,
    "draft_event_edits": Edit,
    "draft_event_status": Status,
}


class Team(Command):
    action: Literal[
        "approve",
        "invite",
        "revoke_guest",
        "add_to_group",
        "remove_from_group",
        "create_group",
    ]
    entry: int | None = None
    person: Label | None = None
    group: Label | None = None


class Notice(Command):
    action: Literal["remind", "notify"]
    entry: int
    audience: Literal["everyone", "group"]
    channel: Literal["private", "group"] | None = None
    group: Label | None = None
    send_at: str | None = Field(
        default=None, pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$"
    )


def calendar(data):
    return sorted(
        (e for e in data["events"] if data["role"] != "guest" or not e["cancelled"]),
        key=lambda e: e["start"],
    )


def entry(events, index):
    require(index and 1 <= index <= len(events), copy_text("errors.which_event"))
    return events[index - 1]


def label(e):
    return f"{event_name(e)} · {e['location']}"


def clock_time(value):
    hour, minute = map(int, value.split(":"))
    minutes = f":{minute:02d}" if minute else ""
    return f"{hour % 12 or 12}{minutes}{'am' if hour < 12 else 'pm'}"


def when(value, *, include_year=False):
    date = datetime.fromisoformat(value)
    year = f" {date.year}" if include_year else ""
    return f"{date:%A} {date.day} {date:%b}{year} {clock_time(value[11:16])}"


def event_name(event):
    return copy_text("events.name", title=event["title"], time=when(event["start"]))


RSVP_LABELS = {"yes": "Yes", "no": "No", "limited": "Limited (0.5)", "": "Unanswered"}


def unique(rows, name, *, kind="full"):
    key = name_key(name) if name else ""
    matches = [
        p
        for p in rows
        if key
        and key in {name_key(value) for value in [p["name"], *p.get("aliases", [])]}
    ]
    require(
        len(matches) == 1,
        copy_text("errors.which_group")
        if kind == "group"
        else copy_text("errors.which_person"),
    )
    return matches[0]


def vote(data, e, item, prior):
    require(not e["cancelled"], copy_text("errors.event_cancelled"))
    old = next(
        (
            r
            for r in data["replies"]
            if r["player"] == data["me"] and r["event"] == e["id"]
        ),
        {},
    )
    arrival = item.arrival is not None or item.minutes_late is not None
    departure = item.departure is not None
    require(
        item.answer is not None or item.remark is not None or arrival or departure,
        copy_text("errors.rsvp_change"),
    )
    require(
        (arrival, departure)
        == (item.timing in ("arrival", "range"), item.timing in ("departure", "range")),
        copy_text("errors.timing"),
    )
    if item.timing == "range":
        require(
            bool(item.arrival or item.minutes_late is not None) == bool(item.departure),
            copy_text("errors.range"),
        )
    if item.answer == "clear":
        require(
            not arrival and not departure and item.remark is None,
            copy_text("errors.clear"),
        )
    base = prior or old
    answer = item.answer if item.answer is not None else base.get("answer")
    require(answer, copy_text("errors.answer"))
    if answer == "clear":
        answer = ""
    fields = {
        k: base.get(k) or "" if getattr(item, k) is None else getattr(item, k)
        for k in ("arrival", "departure", "remark")
    }
    if answer == "limited" and (item.answer == "limited" or item.remark is not None):
        require(
            fields["remark"].strip()
            and (item.remark is not None or base.get("answer") == "limited"),
            copy_text("errors.limited"),
        )
    if item.minutes_late is not None:
        require(item.arrival is None, copy_text("errors.delay"))
        start = datetime.fromisoformat(e["start"])
        arrival = start + timedelta(minutes=item.minutes_late)
        require(arrival.date() == start.date(), copy_text("errors.arrival_date"))
        fields["arrival"] = arrival.strftime("%H:%M")
    if answer in ("", "no"):
        require(
            not item.arrival and not item.departure and item.minutes_late is None,
            copy_text("errors.attendance"),
        )
        fields.update(arrival="", departure="")
    if not answer:
        fields["remark"] = ""
    cmd = Reply(
        kind="reply",
        event=e["id"],
        event_version=e["version"],
        version=old.get("version", 0),
        answer=answer,
        **fields,
    )
    if not e["end"] or e["start"][:10] == e["end"][:10]:
        require(
            not cmd.departure or cmd.departure > e["start"][11:],
            copy_text("errors.departure"),
        )
        require(
            not e["end"] or not cmd.arrival or cmd.arrival < e["end"][11:],
            copy_text("errors.arrival"),
        )
    change = cmd.model_dump()
    changes = rsvp_changes(old, change)
    if not changes:
        changes = [
            copy_text("rsvp.already", answer=RSVP_LABELS[answer])
            if answer
            else copy_text("rsvp.already_clear")
        ]
    return change, label(e) + "\n" + "\n".join(changes)


def rsvp_changes(before, after):
    changes = differences(
        before,
        dict(after, remark=after["remark"].strip()),
        {
            "arrival": copy_text("drafts.arrival"),
            "departure": copy_text("drafts.departure"),
            "remark": copy_text("drafts.remark"),
        },
        {"arrival": clock_time, "departure": clock_time},
    )
    previous = before.get("answer") or ""
    answer = after["answer"]
    if previous != answer:
        changes.insert(0, f"RSVP · {RSVP_LABELS[previous]} → {RSVP_LABELS[answer]}")
    return changes


def differences(before, after, labels, formatters=None):
    lines = []
    for key, label in labels.items():
        old, new = before.get(key) or "", after.get(key) or ""
        if old != new:
            formatter = formatters.get(key) if formatters else None
            old = formatter(old) if formatter and old else old
            new = formatter(new) if formatter and new else new
            lines.append(
                copy_text(
                    "drafts.difference",
                    label=label,
                    before=old or copy_text("drafts.unset"),
                    after=new or copy_text("drafts.unset"),
                )
            )
    return lines


def event_fields():
    return {
        "title": copy_text("drafts.title"),
        "event_type": copy_text("drafts.type"),
        "start": copy_text("drafts.start"),
        "end": copy_text("drafts.end"),
        "location": copy_text("drafts.venue"),
        "description": copy_text("drafts.description"),
    }


def edit(events, item, local):
    if isinstance(item, Create):
        base = item.model_dump(exclude_none=True)
        base.setdefault("title", item.event_type)
        original = None
    else:
        original = entry(events, item.entry)
        require(original["start"] > local, copy_text("errors.upcoming"))
        if isinstance(item, Status):
            require(
                bool(original["cancelled"]) == (item.action == "restore"),
                copy_text("errors.status"),
            )
            return dict(
                kind=item.action, event=original["id"], version=original["version"]
            ), copy_text("drafts.status", action=item.action, event=label(original))
        require(not original["cancelled"], copy_text("errors.event_cancelled"))
        base = {
            k: original[k] for k in ("id", "version", *event_fields()) if k in original
        }
        changes = item.model_dump(exclude={"entry"}, exclude_none=True)
        if "start" in changes and base["end"] and "end" not in changes:
            duration = datetime.fromisoformat(base["end"]) - datetime.fromisoformat(
                base["start"]
            )
            changes["end"] = (
                datetime.fromisoformat(changes["start"]) + duration
            ).isoformat(timespec="minutes")
        base.update(changes)
    cmd = Event(kind="event", **base)
    require(cmd.start > local, copy_text("errors.future"))
    require(
        not any(ev["id"] != cmd.id and ev["start"] == cmd.start for ev in events),
        copy_text("errors.reserved"),
    )
    if original is None:
        lines = [copy_text("drafts.add", event=label(base), event_type=cmd.event_type)]
        if cmd.end:
            lines.append(copy_text("drafts.ends", time=when(cmd.end)))
        if cmd.description:
            lines.append(copy_text("drafts.details", description=cmd.description))
        return cmd.model_dump(), "\n".join(lines)
    updated = cmd.model_dump()
    before, after = dict(original), dict(updated)
    for key in ("start", "end"):
        old, new = original[key], updated[key]
        include_year = bool(old and new and old[:4] != new[:4])
        if old:
            before[key] = when(old, include_year=include_year)
        if new:
            after[key] = when(new, include_year=include_year)
    lines = differences(before, after, event_fields())
    require(lines, copy_text("errors.event_unchanged"))
    return updated, copy_text("drafts.update") + label(original) + "\n" + "\n".join(
        lines
    )


def player_command(person, role, groups):
    return SavePlayer(
        kind="player",
        role=role,
        groups=sorted(groups),
        active=bool(person["active"]),
        **{k: person[k] for k in ("id", "name", "gender", "version")},
    ).model_dump()


def membership_scope(data, player_ids, group_id):
    players = {player["id"]: player for player in data["players"]}
    group = next((g for g in data["groups"] if g["id"] == group_id), None)
    return dict(
        group=group,
        players=[
            dict(
                id=pid,
                version=players[pid]["version"],
                groups=sorted(players[pid]["groups"]),
            )
            for pid in sorted(player_ids)
            if pid in players
        ],
    )


def membership_changes(data, items):
    first = items[0]
    require(first.group, copy_text("errors.group"))
    group = unique(data["groups"], first.group, kind="group")
    add = first.action == "add_to_group"
    seen = set()
    actions = []
    unchanged = []
    for item in items:
        require(
            item.action == first.action
            and item.group
            and item.group.casefold() == group["name"].casefold()
            and item.entry is None,
            copy_text("errors.membership"),
        )
        person = unique(data["players"], item.person)
        require(
            person["role"] in ("member", "admin"),
            copy_text("errors.approved"),
        )
        require(person["id"] not in seen, copy_text("errors.repeat"))
        seen.add(person["id"])
        groups = set(person["groups"])
        if (group["id"] in groups) == add:
            unchanged.append(person["name"])
            continue
        (groups.add if add else groups.remove)(group["id"])
        actions.append(player_command(person, person["role"], groups))
    require(actions, copy_text("errors.group_unchanged"))
    count = len(actions)
    verb, direction = ("add", "to") if add else ("remove", "from")
    if count == 1:
        lines = [
            copy_text(
                "drafts.membership",
                verb=verb,
                name=actions[0]["name"],
                direction=direction,
                group=group["name"],
            )
        ]
    else:
        lines = [
            copy_text(
                "drafts.memberships",
                verb=verb,
                count=count,
                direction=direction,
                group=group["name"],
            )
        ]
        lines.extend("• " + action["name"] for action in actions)
    if unchanged:
        lines.append(copy_text("drafts.unchanged") + ", ".join(unchanged))
    return reviewed(actions, ["\n".join(lines)]) | {
        "membership": membership_scope(data, seen, group["id"])
    }


def team(data, events, item, local):
    action = item.action
    if action == "create_group":
        require(
            item.group
            and not any(
                g["name"].casefold() == item.group.casefold() for g in data["groups"]
            ),
            copy_text("errors.group_name"),
        )
        return Group(kind="group", name=item.group).model_dump(), copy_text(
            "drafts.create_group", group=item.group
        )
    if action == "approve":
        person = unique(data["players"], item.person)
        require(
            person.get("registration_status") == "submitted",
            copy_text("errors.not_submitted"),
        )
        return player_command(person, "member", person["groups"]), copy_text(
            "drafts.approve", name=person["name"]
        )
    e = entry(events, item.entry)
    require(not e["cancelled"] and e["start"] > local, copy_text("errors.active"))
    if action == "invite":
        return Invite(
            kind="invite", event=e["id"], version=e["version"]
        ).model_dump(), copy_text("drafts.invite") + label(e) + "."
    if action == "revoke_guest":
        person = unique(data["players"], item.person)
        invites = [
            i
            for i in data["invites"]
            if i["player"] == person["id"] and i["event"] == e["id"]
        ]
        require(len(invites) == 1, copy_text("errors.no_invite"))
        return Revoke(kind="revoke", id=invites[0]["id"]).model_dump(), copy_text(
            "drafts.revoke", name=person["name"], event=label(e)
        )
    require(isinstance(item, Notice))
    require(
        (item.audience == "group") == bool(item.group),
        copy_text("errors.audience"),
    )
    group = unique(data["groups"], item.group, kind="group") if item.group else None
    gid = group["id"] if group else None
    audience = group["name"] if group else copy_text("drafts.everyone")
    if item.send_at:
        datetime.strptime(item.send_at, "%Y-%m-%dT%H:%M")
        require(local < item.send_at < e["start"], copy_text("errors.send_time"))
    channel = item.channel or ("group" if action == "notify" else "private")
    require(
        action != "notify" or channel == "group",
        copy_text("errors.channel"),
    )
    destination = data.get("announcement") or {}
    if channel == "group":
        require(
            destination.get("connected"),
            copy_text("errors.destination"),
        )
    targets = [
        p
        for p, r in attendance_rows(data, e)
        if p["telegram_id"] > 0
        and (not gid or gid in p["groups"])
        and (
            not r.get("answer")
            if action == "remind"
            else r.get("answer") in ("yes", "limited")
        )
    ]
    require(
        targets,
        copy_text("errors.no_targets"),
    )
    description = (
        copy_text("reminders.reminder")
        if action == "remind"
        else copy_text("drafts.update_label")
    )
    recipients = (
        copy_text("drafts.awaiting")
        if action == "remind"
        else copy_text("drafts.attending")
    )
    send_time = when(item.send_at) if item.send_at else copy_text("drafts.immediate")
    line = copy_text(
        "drafts.notice",
        description=description,
        event=label(e),
        audience=audience,
        count=len(targets),
        people=copy_text("general.person" if len(targets) == 1 else "general.people"),
        recipients=recipients,
    )
    if channel == "group":
        line += copy_text(
            "drafts.post", title=destination["title"], send_time=send_time
        )
    else:
        line += copy_text("drafts.send", send_time=send_time)
        names = ", ".join(p["name"] for p in targets)
        if len(line) + len(names) < 3200:
            line += "\n" + names
    return dict(
        kind=action,
        channel=channel,
        generation=destination.get("generation"),
        roster_name=group["name"] if group else None,
        event=e["id"],
        version=e["version"],
        group=gid,
        send_at=item.send_at,
        targets=[p["id"] for p in targets],
    ), line


def reviewed(actions, lines):
    preview = "\n\n".join(
        [*lines, copy_text("drafts.confirm_hint", button=copy_text("general.confirm"))]
    )
    require(
        len(preview) <= 3300,
        copy_text("errors.too_long"),
    )
    return dict(actions=actions, preview=preview)


def build(data, local, tool, items, previous=None):
    require(allowed(data, "reply"))
    require(type(items) is list and 1 <= len(items) <= 32, copy_text("errors.batch"))
    events = calendar(data)
    if tool != "draft_rsvps":
        require(allowed(data, "manage"))
    if tool in ("draft_team", "draft_notice"):
        model = Notice if tool == "draft_notice" else Team
        changes = [model.model_validate(raw) for raw in items]
        if changes[0].action in ("add_to_group", "remove_from_group"):
            return membership_changes(data, changes)
        require(
            len(changes) == 1,
            copy_text("errors.single"),
        )
        cmd, line = team(data, events, changes[0], local)
        return reviewed([cmd], [line])
    prior = {
        c["event"]: c
        for c in (previous or {}).get("actions", [])
        if c["kind"] == "reply"
    }
    actions = []
    lines = []
    seen = set()
    for raw in items:
        if tool == "draft_rsvps":
            item = Vote.model_validate(raw)
            e = entry(events, item.entry)
            require(e["start"] > local, copy_text("errors.choose_upcoming"))
            cmd, line = vote(data, e, item, prior.get(e["id"]))
            key = e["id"]
        else:
            require(tool in EVENT_TOOLS, copy_text("errors.operation"))
            change = EVENT_TOOLS[tool].model_validate(raw)
            if (
                isinstance(change, Status)
                and change.action == "cancel"
                and entry(events, change.entry)["cancelled"]
            ):
                continue
            cmd, line = edit(events, change, local)
            key = cmd.get("event") or cmd.get("id") or cmd["start"]
        require(key not in seen, copy_text("errors.one_change"))
        seen.add(key)
        actions.append(cmd)
        lines.append(line)
    require(actions, copy_text("errors.already_cancelled"))
    if tool in EVENT_TOOLS and tool != "draft_new_events":
        require(
            len({a["kind"] for a in actions}) == 1,
            copy_text("errors.one_operation"),
        )
    return reviewed(actions, lines)
