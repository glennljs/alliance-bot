"""Render the shared attendance view as literal Google Sheets cells."""

from collections import Counter, defaultdict
from datetime import datetime
from itertools import groupby

from .attendance import event_players
from .drafts import clock_time

LABELS = {"yes": "Yes", "limited": "0.5", "no": "No", "": "—"}
COLORS = {
    "heading": ("193650", "ffffff"),
    "current": ("00695c", "ffffff"),
    "section": ("d8e8f4", "163550"),
    "total": ("e4f2ee", "10463c"),
    "name": ("ffffff", "193650"),
    "yes": ("d9f3e4", "155832"),
    "limited": ("fff0c5", "854800"),
    "no": ("fce0df", "902322"),
    "": ("f5f7fa", "636e7d"),
    "absent": ("e9edf2", "808993"),
}


def color(hex_value):
    return dict(
        zip(("red", "green", "blue"), (v / 255 for v in bytes.fromhex(hex_value)))
    )


def cell(value, style, *, left=False, link=None):
    background, foreground = COLORS[style]
    font = dict(
        foregroundColor=color(foreground),
        bold=style in ("heading", "current", "section", "total"),
    )
    if link:
        font["link"] = {"uri": link}
        font["underline"] = True
    return dict(
        userEnteredValue={
            "numberValue" if isinstance(value, int) else "stringValue": value
        },
        userEnteredFormat=dict(
            backgroundColor=color(background),
            textFormat=font,
            horizontalAlignment="LEFT" if left else "CENTER",
            verticalAlignment="MIDDLE",
            wrapStrategy="WRAP",
        ),
    )


def reply_cell(reply):
    answer = reply.get("answer") or ""
    lines = [LABELS[answer]]
    times = [
        label + clock_time(reply[key])
        for key, label in (("arrival", "From "), ("departure", "Until "))
        if reply.get(key)
    ]
    if times:
        lines.append(" · ".join(times))
    if reply.get("remark"):
        lines.append(reply["remark"])
    return cell("\n".join(lines), answer)


def gender(player):
    # Revision 007 normalized live players, but older frozen rosters keep legacy labels.
    value = player["gender"]
    return {"men": "Male", "women": "Female", "male": "Male", "female": "Female"}.get(
        value.strip().lower(), value
    )


def section(grouping, player, groups):
    if grouping == "gender":
        return gender(player)
    if grouping == "group":
        return (
            ", ".join(g["name"] for g in groups if g["id"] in player["groups"])
            or "Ungrouped"
        )
    return "All players"


def column_name(index):
    result = ""
    while index:
        index, digit = divmod(index - 1, 26)
        result = chr(65 + digit) + result
    return result


def summary_cell(counts, key, style):
    result = cell(counts[key], style)
    if key in ("attending", "limited", ""):
        female = counts[key, "Female"]
        male = counts[key, "Male"]
        unspecified = counts[key] - female - male
        breakdown = f"{female}F / {male}M"
        if unspecified:
            breakdown += f" / {unspecified}U"
        # Keep the underlying total numeric for spreadsheet calculations.
        result["userEnteredFormat"]["numberFormat"] = {
            "type": "NUMBER",
            "pattern": f'0" ({breakdown})"',
        }
    return result


def matrix(data, local_time, url):
    month = local_time[:7]
    events = [e for e in data["events"] if not e["cancelled"]]
    hidden = [(e.get("end") or e["start"]) <= local_time for e in events]
    grouping = data["settings"]["grouping"]
    replies = {(r["event"], r["player"]): r for r in data["replies"]}
    names = defaultdict(dict)
    genders = set()
    columns = []
    totals = []
    headings = []
    months = []
    for event in events:
        groups = event.get("history", {}).get("groups", data["groups"])
        answers = {}
        counts = Counter()
        for player in event_players(data, event):
            key = section(grouping, player, groups)
            pid = player["id"]
            names[key][pid] = player["name"]
            reply = replies.get((event["id"], pid), {})
            answers[key, pid] = reply
            answer = reply.get("answer") or ""
            player_gender = gender(player)
            counts[answer] += 1
            counts[answer, player_gender] += 1
            if answer in ("yes", "limited"):
                counts["attending"] += 1
                counts["section", key] += 1
                counts["attending", player_gender] += 1
            genders.add(player_gender)
        columns.append(answers)
        totals.append(counts)
        start = datetime.fromisoformat(event["start"])
        months.append(event["start"][:7])
        title = (
            f"{start:%a %d %b %Y} · {clock_time(event['start'][11:])}\n{event['title']}"
        )
        if event.get("history", {}).get("estimated"):
            title += "\nEstimated roster"
        headings.append(cell(title, "current" if months[-1] == month else "heading"))

    for player in data["players"]:
        if player["role"] in ("member", "admin"):
            names[section(grouping, player, data["groups"])][player["id"]] = player[
                "name"
            ]

    target = next((i for i, past in enumerate(hidden, 2) if not past), None)
    link = f"{url}&range={column_name(target)}1" if target else None
    label = (
        "Jump to " + datetime.strptime(months[target - 2], "%Y-%m").strftime("%b %Y")
        if target
        else "No upcoming events"
    )
    player_count = len(
        {pid for section_players in names.values() for pid in section_players}
    )
    label = f"Players · {player_count}\n{label}"
    rows = [[cell(label, "heading", left=True, link=link), *headings]]

    def summary(label, key, style="total"):
        rows.append(
            [
                cell(label, style, left=True),
                *(summary_cell(c, key, style) for c in totals),
            ]
        )

    summary("Attending", "attending")
    summary("Limited", "limited")
    summary("Unanswered", "")
    if grouping != "gender":
        for label in sorted(genders):
            summary(label, ("attending", label))
    frozen = len(rows)
    for key, players in sorted(names.items()):
        summary(f"{key} · {len(players)}", ("section", key), "section")
        for pid, name in sorted(
            players.items(), key=lambda pair: (pair[1].casefold(), pair[0])
        ):
            row = [cell(name, "name", left=True)]
            for answers in columns:
                reply = answers.get((key, pid))
                row.append(
                    reply_cell(reply) if reply is not None else cell("·", "absent")
                )
            rows.append(row)
    rows.append([cell("Last published", "heading", left=True)])
    return rows, frozen, months, hidden


def batch(sheet_id, rendered, timestamp, grid):
    rows, frozen, months, hidden = rendered
    rows[-1] = [cell("Last published\n" + timestamp, "heading", left=True)]
    width = len(months) + 1
    properties = dict(
        rowCount=max(grid["rowCount"], len(rows)),
        columnCount=max(grid["columnCount"], width, 2),
        frozenRowCount=frozen,
        frozenColumnCount=1,
    )
    requests = [
        {
            "updateSheetProperties": dict(
                properties=dict(
                    sheetId=sheet_id, title="Attendance", gridProperties=properties
                ),
                fields="title," + ",".join("gridProperties." + k for k in properties),
            )
        },
        {
            "updateCells": dict(
                range=dict(sheetId=sheet_id),
                rows=[dict(values=row) for row in rows],
                fields="userEnteredValue,userEnteredFormat,note,textFormatRuns",
            )
        },
    ]
    for start, end, size in ((0, 1, 224), (1, width, 180)):
        if start < end:
            requests.append(
                {
                    "updateDimensionProperties": dict(
                        range=dict(
                            sheetId=sheet_id,
                            dimension="COLUMNS",
                            startIndex=start,
                            endIndex=end,
                        ),
                        properties=dict(pixelSize=size),
                        fields="pixelSize",
                    )
                }
            )

    # A reschedule can move an upcoming event into a previously hidden column.
    # Clear leftover hidden columns too when cancellations shrink the matrix.
    def visibility(start, end, past):
        requests.append(
            {
                "updateDimensionProperties": dict(
                    range=dict(
                        sheetId=sheet_id,
                        dimension="COLUMNS",
                        startIndex=start,
                        endIndex=end,
                    ),
                    properties=dict(hiddenByUser=past),
                    fields="hiddenByUser",
                )
            }
        )

    start = 1
    for past, columns in groupby(hidden):
        end = start + sum(1 for _ in columns)
        visibility(start, end, past)
        start = end
    if start < properties["columnCount"]:
        visibility(start, properties["columnCount"], False)
    for i, month in enumerate(months, 1):
        if i > 1 and month != months[i - 2]:
            requests.append(
                {
                    "updateBorders": dict(
                        range=dict(
                            sheetId=sheet_id,
                            startColumnIndex=i,
                            endColumnIndex=i + 1,
                            startRowIndex=0,
                            endRowIndex=len(rows) - 1,
                        ),
                        left=dict(style="SOLID_MEDIUM", color=color("7691a8")),
                    )
                }
            )
    requests.append(
        {
            "autoResizeDimensions": dict(
                dimensions=dict(
                    sheetId=sheet_id, dimension="ROWS", startIndex=0, endIndex=len(rows)
                )
            )
        }
    )
    return requests
