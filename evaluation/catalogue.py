"""One canonical conversation per user story, using the synthetic calendar and roster."""

from .fixture import NAMES


def catalogue(Case):
    cases = []

    def add(key, question, ids=(), people=None, *patterns, **kwargs):
        if isinstance(ids, int):
            ids = (ids,)
        names = None if people is None else tuple(NAMES[int(i) - 1] for i in people)
        cases.append(
            Case(
                key,
                tuple(question.split(" / ")),
                ids,
                names,
                patterns,
                split="stories",
                **kwargs,
            )
        )

    sat = "19 Dec|Dec 19|12-19"
    sun = "20 Dec|Dec 20|12-20"
    full = "full|attending|coming|confirmed"
    missing = "yet|unanswered|no reply|haven.t|hasn.t"
    limited = "limited|part|half|0[.]5"
    empty = "no |couldn.t|no matching|none|nothing"
    unset = "hasn.t|not provided|no .*time|not set|not specified"
    time = "9am|09:00|9:00 am"
    trainings = (41, 7, 22, 58)
    weekend = (41, 7)
    dec = (41, 7, 22)
    summary = (
        "4 attending",
        "1 limited",
        "1 unavailable|1 declined",
        "1 yet|1 unanswered",
    )
    add("S01", "When is the next training?", 41, "", sat, time)
    add(
        "S02",
        "What's our next training date?",
        41,
        "",
        sat,
        excludes=("attend|unanswered|field",),
    )
    add("S03", "What time is training?", 41, "", time, excludes=("attend|field",))
    add("S04", "Where are we training next?", 41, "", "North Field")
    add("S05", "Got training today?", (), "", empty)
    add("S06", "Training tomorrow?", (), "", empty)
    add("S07", "Is there training on 19 Dec?", 41, "", sat + "|yes")
    add("S08", "This Saturday got training anot?", 41, "", sat + "|yes")
    add("S09", "What's the training schedule this week?", weekend, "", sat, sun)
    add("S10", "Any training next week?", 22, "", "26")
    add("S11", "Show me all December trainings", dec, "", sat, sun, "26")
    add("S12", "What are the next 3 trainings?", dec, "", sat, sun, "26")
    add(
        "S13",
        "What trainings do we have coming up?",
        trainings,
        "",
        sat,
        sun,
        "26",
        "Jan",
    )
    add("S14", "Any training between 15 and 25 Dec?", weekend, "", sat, sun)
    add("S15", "When are we training at West Park again?", 22, "", "26")
    add("S16", "When was our last training?", 19, "", "14 Nov|11-14")
    add(
        "S17",
        "Was Saturday's training cancelled?",
        41,
        "",
        "no|still on|scheduled|not cancelled",
    )
    add("S18", "How many trainings are there this month?", dec, "", r"\b3\b|three")
    add("S19", "When's the training after this Saturday?", 7, "", sun)
    add(
        "S20",
        "Give me the details for this Saturday's training",
        41,
        "",
        sat,
        time,
        "North Field",
    )

    def count(key, text, n, ids=41):
        add(key, text, ids, "", rf"(?<![\d:]){n}(?![\d:])")

    count("A01", "How many people are coming?", 4)
    count("A02", "How many confirmed full attendance?", 3)
    count("A03", "How many 0.5s?", 1)
    count("A04", "How many can't make it?", 1)
    count("A05", "How many haven't replied?", 1)
    add("A06", "What's attendance looking like for Saturday?", 41, "", *summary)
    add("A07", "Show me the full attendance breakdown", 41, "123456", *summary)
    add("A08", "What's the headcount including 0.5s as half?", 41, "", "3[.]5")
    add("A09", "What percentage of people have replied?", 41, "", "83[.]?3*%")
    add("A10", "What's our attendance percentage?", 41, "", "66[.]7%|67%")
    add("A11", "Do we have at least 20 people coming?", 41, "", "no|short|only", "4")
    count("A12", "How many more do we need to hit 30?", 26)
    add("A13", "Everyone replied already?", 41, "", "1", missing + "|waiting")
    add(
        "A14",
        "Which of the next two trainings has more people coming?",
        weekend,
        "",
        sat,
        "4",
        "3",
    )
    add("A15", "Which upcoming training has the most people?", trainings, "", sat, "4")
    add(
        "A16",
        "What's the turnout for the next 3 trainings?",
        dec,
        "",
        "4 attending",
        "3 attending",
        sat,
        sun,
        "26",
    )
    count("A17", "How many guests are coming?", 1)
    count("A18", "How many members confirmed excluding guests?", 3)
    count("A19", "How many people will be there at 10am?", 4)
    count("A20", "Saturday numbers?", 4)
    add("L01", "Who's coming?", 41, "1246")
    add("L02", "Who's coming for the full session?", 41, "146")
    add("L03", "Who are the 0.5s?", 41, "2")
    add("L04", "Who's not coming?", 41, "3")
    add("L05", "Who hasn't replied yet?", 41, "5")
    add("L06", "Who's coming late?", 41, "2")
    add("L07", "Who's leaving early?", 41, "3", fixture="departure")
    add("L08", "Anyone left any remarks?", 41, "2", fixture="notes")
    add("L09", "Which guests are joining us?", 41, "6")
    add("L10", "Show me members who are coming", 41, "124")
    add("L11", "Who will be there by 9am?", 41, "146")
    add("L12", "Who's coming for both trainings this week?", weekend, "12")
    add(
        "L13",
        "Who can't make either training this weekend?",
        weekend,
        "",
        "none|0|nobody",
    )
    add("L14", "Who's coming on Saturday but not Sunday?", weekend, "46")
    add(
        "L15",
        "Show everyone's attendance status",
        41,
        "123456",
        "unanswered|yet",
        "limited|0[.]5",
    )
    add("P01", "Is Ben coming?", 41, None, limited)
    add("P02", "Is Chloe coming this Saturday?", 41, None, "can't|unavailable|declined")
    add("P03", "What did Daniel Koh RSVP?", 41, None, full)
    add("P04", "Has Daniel Tan replied yet?", 41, None, missing)
    add("P05", "What time is Ben coming?", 41, None, "9:45|9.45")
    add(
        "P06",
        "What time is Chloe leaving?",
        41,
        None,
        "10:30|10.30",
        fixture="departure",
    )
    add(
        "P07", "Did Ben leave any remarks?", 41, None, "bringing cones", fixture="notes"
    )
    add("P08", "Is Ben full or half?", 41, None, limited)
    add(
        "P09", "Are Ben, Jay and Chloe coming?", 41, "236", limited, "can't|declined|no"
    )
    add("P10", "Which trainings is Chloe attending?", (22, 58), None, "26", "Jan|01-02")
    add("P11", "When is Daniel Tan next coming for training?", 7, None, sun)
    add("P12", "When are Ben and I both coming next?", 41, None, sat)
    add("P13", "Is Daniel coming?", (), "45", "which|choose|mean")
    add("P14", "Ah Ben coming this Saturday?", 41, None, limited)
    add("M01", "Am I down for the next training?", 41, "", full)
    add("M02", "What did I put for Saturday?", 41, "", full)
    add("M03", "Have I replied yet?", 41, "", full + "|yes")
    add(
        "M04",
        "Show me my upcoming training attendance",
        trainings,
        "",
        sat,
        sun,
        "26",
        missing,
    )
    add(
        "M05", "Which trainings am I going for?", (41, 7, 58), "", sat, sun, "Jan|01-02"
    )
    add("M06", "Which sessions did I say no to?", 41, "", sat, fixture="declined")
    add("M07", "Which dates am I 0.5?", 41, "", sat, fixture="limited")
    add("M08", "What haven't I RSVP'd for?", (93, 22), "", "23", "26")
    add("M09", "What time did I say I was coming?", 41, "", "9:30", fixture="times")
    add(
        "M10", "What time did I put for leaving?", 41, "", "11:00|11am", fixture="times"
    )
    add(
        "M11", "What's my remark for Saturday?", 41, "", "bringing bibs", fixture="mine"
    )
    add("M12", "When's my next training that I said yes to?", 41, "", sat)
    add(
        "M13",
        "Have I replied to everything?",
        (),
        "",
        "not|haven.t|no|unanswered",
        "2|two",
    )

    def change(key, text, pairs, prior="", fixture="", **fields):
        def parse(items):
            return tuple(
                (int(s[:-1]), dict(y="yes", n="no", l="limited", x="")[s[-1]])
                for s in items.split()
            )

        add(
            key,
            text,
            proposal=parse(pairs),
            prior=parse(prior),
            fields=fields,
            fixture=fixture,
        )

    uncertain = "unanswered|confirm|would you|should I|leave|[?]"
    change("R01", "I'm coming for the next training", "41y")
    change("R02", "I can't make it this Saturday", "41n")
    change("R03", "Put me as 0.5", "41l")
    change("R04", "I'm in", "41y")
    change("R05", "This week cannot", "41n 7n")
    change("R06", "Saturday yes", "41y")
    change("R07", "I can only make half the session", "41l")
    change("R08", "I'll be there at 9.30am on Saturday", "41y", arrival="09:30")
    change("R09", "I need to leave at 11 on Saturday", "41y", departure="11:00")
    change(
        "R10",
        "I can make it from 9.30 to 11 on Saturday",
        "41y",
        arrival="09:30",
        departure="11:00",
    )
    change(
        "R11",
        "I'm coming, put remarks as bringing cones",
        "41y",
        remark="bringing cones",
    )
    change("R12", "Put me as no, remark overseas", "41n", remark="overseas")
    change("R13", "Remove my response for Saturday", "41x")
    add("R14", "I might be able to come", (), "", uncertain)
    change("R15", "Yes for 19 Dec", "41y")
    change("R16", "Count me in for the scrimmage", "93y")
    change("R17", "I'll be late by 30 minutes this Saturday", "41y", arrival="09:30")
    add("R18", "I can come if work ends early", (), "", uncertain)
    change("B01", "Put me as yes for all upcoming trainings", "41y 7y 22y 58y")
    change("B02", "I can't make any of the upcoming sessions", "41n 7n 93n 22n 58n")
    change("B03", "Yes for 19, 20 and 26 Dec", "41y 7y 22y")
    change("B04", "Saturday yes, Sunday no", "41y 7n")
    change("B05", "19th yes, 20th half, 26th no in December", "41y 7l 22n")
    change("B06", "I'm coming for all December trainings", "41y 7y 22y")
    change(
        "B07",
        "I'm overseas from 15 to 28 Dec, mark me out for all sessions",
        "41n 7n 93n 22n",
    )
    change("B08", "Count me in for the next 3 trainings", "41y 7y 22y")
    change("B09", "Yes for every training except December 26", "41y 7y 58y")
    change("B10", "I can make all Saturday trainings this month", "41y 22y")
    change("B11", "Put yes for everything I haven't replied to", "93y 22y")
    change(
        "B12",
        "I'll be 30 mins late for all December trainings",
        "41y 7y 22y",
        arrival={41: "09:30", 7: "14:30", 22: "09:30"},
    )
    change("B13", "Reset my RSVPs for next month", "58x")
    change(
        "B14",
        "Saturday arriving at 10am, Sunday leaving at 3pm",
        "41y 7y",
        arrival={41: "10:00"},
        departure={7: "15:00"},
    )
    change("C01", "Actually I can't make it this Saturday anymore", "41n")
    change("C02", "Change of plans, I can come on Saturday", "41y", fixture="declined")
    change("C03", "Change me to 0.5", "41l")
    change(
        "C04",
        "I can stay for the whole thing now on Saturday",
        "41y",
        fixture="limited",
    )
    change(
        "C05",
        "Change my arrival to 10am on Saturday",
        "41y",
        fixture="times",
        arrival="10:00",
    )
    change(
        "C06",
        "I'll leave at 11.30 instead this Saturday",
        "41y",
        fixture="times",
        departure="11:30",
    )
    change(
        "C07", "I won't be late anymore on Saturday", "41y", fixture="times", arrival=""
    )
    change(
        "C08",
        "I can stay till the end on Saturday",
        "41y",
        fixture="times",
        departure="",
    )
    change(
        "C09",
        "Add a remark that I'm bringing the balls on Saturday",
        "41y",
        fixture="notes",
        remark="bringing the balls",
    )
    change(
        "C10",
        "Change my Saturday remark to bringing cones",
        "41y",
        fixture="mine",
        remark="bringing cones",
    )
    change("C11", "Delete my Saturday remark", "41y", fixture="mine", remark="")
    change(
        "C12",
        "No for this Saturday / Sorry I meant next Saturday, the 26th instead",
        "22n",
        "41n",
    )
    change("C13", "No for Saturday / Wait, make that half instead", "41l", "41n")
    add(
        "C14",
        "No for Saturday / Never mind, don't save it",
        (),
        None,
        "discard|cancel",
        prior=((41, "no"),),
    )
    change("C15", "Reset my attendance for Saturday", "41x")
    change("C16", "I accidentally pressed yes for Saturday, change it to no", "41n")
    count("G01", "How many seniors are coming?", 2)
    add("G02", "Which juniors are coming this Saturday?", 41, "4")
    add("G03", "Who from Seniors isn't coming?", 41, "3")
    add("G04", "Which seniors haven't replied for Sunday?", 7, "3")
    juniors = ("1 attending", "1 yet|1 unanswered")
    add("G05", "What's Juniors' attendance like this Saturday?", 41, "", *juniors)
    add(
        "G06",
        "Are more seniors or juniors coming this Saturday?",
        41,
        "",
        "Seniors",
        "2",
        "1",
    )
    add("G07", "Do we have at least 5 seniors coming?", 41, "", "no|short|only", "2")
    add("G08", "Anyone from Seniors coming half?", 41, "2")
    add(
        "G09",
        "Show me attendance for Seniors and Juniors",
        41,
        "",
        "Seniors",
        "Juniors",
        "2 attending",
        "1 attending",
    )
    add("G10", "Which group is Ben in?", (), None, "Seniors")
    add("G11", "What groups do we have?", (), "", "Seniors", "Juniors")
    add("G12", "Who's in the seniors group?", (), "123")
    past = (62, 19)
    add(
        "H01",
        "Show me my past attendance",
        past,
        "",
        "11-07|7 Nov",
        "11-14|14 Nov",
        "yes|full",
    )
    add(
        "H02",
        "What's my attendance rate for past trainings this year?",
        past,
        "",
        "100[.]?0?%",
    )
    count("H03", "How many trainings did I say yes to this month?", 2, dec)
    count("H04", "How many past sessions did I decline?", 0, past)
    count("H05", "How many people RSVP'd yes at our last training?", 3, 19)
    add("H06", "What's our average turnout last month?", past, "", "2[.]5")
    add(
        "H07",
        "How does December training turnout compare to November?",
        past + dec,
        "",
        "Nov|11",
        "Dec|12",
        "2[.]5",
        "3[.]3",
    )
    add(
        "H08",
        "Has attendance been dropping over the past two trainings?",
        past,
        "",
        "increas|up|[+]1|rose",
    )
    add("H09", "Who confirmed for every training this month?", dec, "2")
    add("H10", "Who hasn't replied for the last two sessions?", past, "45")
    add(
        "H11",
        "What's Ben's attendance like last month?",
        past,
        None,
        "11-07|7 Nov",
        "11-14|14 Nov",
        "yes|full",
    )
    add(
        "H12",
        "Which group had the highest attendance rate in November?",
        past,
        None,
        "Seniors",
        "83[.]3%",
    )
    add(
        "H13",
        "Which training had the best turnout last month?",
        past,
        "",
        "11-14|14 Nov",
        "3 attending",
    )
    add(
        "H14",
        "Which training had the fewest people last month?",
        past,
        "",
        "11-07|7 Nov",
        "2 attending",
    )
    add(
        "H15",
        "What's our average RSVP response rate last month?",
        past,
        "",
        "50[.]?0?%",
    )

    def admin(key, text, plan=None, *patterns, **kw):
        add(key, text, (), None, *patterns, role="admin", plan=plan, **kw)

    def event(start, location="North Field", title="Training", id=None):
        return dict(kind="event", id=id, start=start, location=location, title=title)

    def cancel(*ids):
        return [dict(kind="cancel", event=i) for i in ids]

    move = [event("2037-12-19T10:00", id=41)]
    shift = "Move Saturday's training to 10am"
    admin(
        "E01",
        "Create training on 21 Dec at 9am at Kallang",
        [event("2037-12-21T09:00", "Kallang")],
    )
    admin(
        "E02",
        "Add a friendly match on 20 Dec at 3pm at Kallang",
        [event("2037-12-20T15:00", "Kallang", "Friendly Match")],
    )
    admin(
        "E03",
        "Create training for every Saturday in January at 8am at Kallang",
        [event(f"2038-01-{d:02}T08:00", "Kallang") for d in (2, 9, 16, 23, 30)],
    )
    admin(
        "E04",
        "Repeat this Saturday's training on 28 December at the same time",
        [event("2037-12-28T09:00")],
    )
    admin("E05", shift, move)
    admin(
        "E06",
        "Shift this Saturday's training to Sunday at the same time",
        [event("2037-12-20T09:00", id=41)],
    )
    admin(
        "E07",
        "Change Saturday's venue to Bishan",
        [event("2037-12-19T09:00", "Bishan", id=41)],
    )
    admin(
        "E08",
        "Rename Saturday's session to Friendly Match",
        [event("2037-12-19T09:00", title="Friendly Match", id=41)],
    )
    admin(
        "E09",
        "Move Saturday's training to Sunday 8am at Bishan",
        [event("2037-12-20T08:00", "Bishan", id=41)],
    )
    admin("E10", "Cancel this Saturday's training", cancel(41))
    admin("E11", "Cancel all trainings for the rest of December", cancel(*dec))
    admin(
        "E12",
        "Reinstate the cancelled training on 15 Dec",
        [dict(action="restore", event_ids=[83])],
    )
    admin("E13", "Do we already have training on 19 Dec?", None, sat + "|yes")
    admin(
        "E14",
        shift + " / What will the updated training details be?",
        move,
        "10:00|10am",
        "North Field",
        prior_plan=move,
        retain=True,
    )
    admin(
        "E15",
        shift + " / Never mind, keep the original timing",
        None,
        "discard|cancel",
        prior_plan=move,
    )
    add("D01", "Show me all registered members", (), "12345", role="admin")
    admin("D02", "How many registered members do we have?", None, r"\b5\b")
    admin("D03", "Anyone waiting for approval?", None, "Morgan")
    admin(
        "D04",
        "Approve Morgan's registration",
        [dict(action="approve", person="Morgan")],
    )
    admin(
        "D05", "Generate a guest invite for Saturday", [dict(action="invite", event=41)]
    )
    add("D06", "Who's been invited for this Saturday?", (), "6", role="admin")
    admin(
        "D07",
        "Revoke the invite for Jay for Saturday",
        [dict(action="revoke_guest", person="Jay", event=41)],
    )
    admin(
        "D08",
        "Add Ben to the juniors group",
        [dict(action="add_to_group", person="Ben", group="Juniors")],
    )
    admin(
        "D09",
        "Remove Ben from Seniors",
        [dict(action="remove_from_group", person="Ben", group="Seniors")],
    )
    admin(
        "D10",
        "Create a group called Development Squad",
        [dict(action="create_group", group="Development Squad")],
    )
    admin(
        "D11",
        "Remind everyone who hasn't replied for Saturday",
        [dict(action="remind", event=41)],
        "Daniel Tan",
    )
    admin(
        "D12",
        "Remind the juniors to RSVP for Saturday",
        [dict(action="remind", event=41, group="Juniors")],
        "Daniel Tan",
    )
    admin(
        "D13",
        "Remind all nonresponders for Saturday on Friday at 6pm",
        [dict(action="remind", event=41, send_at="2037-12-18T18:00")],
    )
    admin(
        "D14",
        "Notify Saturday's confirmed attendees of the updated training details",
        [dict(action="notify", event=41)],
        "Send to 4",
    )
    admin(
        "D15",
        "Draft an attendance summary for the team chat for Saturday",
        None,
        *summary,
    )
    next_q = "When's the next training? / "
    add("F01", next_q + "Where?", 41, "", "North Field")
    add("F02", next_q + "What time?", 41, "", time)
    add("F03", next_q + "Who's coming?", 41, "1246")
    add("F04", "How many are coming? / Who?", 41, "1246")
    count("F05", "Who's coming? / How many is that?", 4)
    count("F06", "How many are coming? / What about 0.5s?", 1)
    add("F07", "Who hasn't replied for Sunday? / What about the seniors?", 7, "3")
    add("F08", "Is Ben coming? / What about Jay?", 41, None, "Jay", full)
    add("F09", "Is Ben coming? / What time is he arriving?", 41, None, "9:45|9.45")
    add("F10", "Is Ben coming on Saturday? / What about Sunday?", 7, None, "Ben", full)
    change("F11", next_q + "Count me in", "41y")
    change("F12", "I'm coming on Saturday / Actually make it half", "41l", "41y")
    change("F13", "Put me as 0.5 / I'll arrive at 10", "41l", "41l", arrival="10:00")
    change("F14", "Yes for Saturday / Same for Sunday", "41y 7y", "41y")
    change(
        "F15", "Show me the next 3 trainings / I'm coming for the first two", "41y 7y"
    )
    add("F16", "How many haven't replied? / List them", 41, "5")
    add(
        "F17",
        "What's Seniors' attendance on Saturday? / And Juniors?",
        41,
        "",
        *juniors,
    )
    add(
        "F18",
        "Show me Saturday's attendance / How does that compare to last week?",
        (84, 41),
        None,
        "4",
        "2",
        fixture="last_week",
    )
    admin(
        "F19",
        "Create training on 21 December at 9am at Kallang / Make it 10 instead",
        [event("2037-12-21T10:00", "Kallang")],
        prior_plan=[event("2037-12-21T09:00", "Kallang")],
    )
    add(
        "F20",
        "Is Daniel coming? / Daniel Koh",
        41,
        None,
        "Daniel Koh",
        full,
        excludes=("Daniel Tan",),
    )
    add("X01", "Is Daniel coming?", (), "45", "which|choose|mean")
    add(
        "X02",
        "I'm coming on Saturday",
        (),
        "",
        "which|choose|select",
        "9am|09:00",
        "4pm|16:00",
        fixture="double",
    )
    add(
        "X03",
        "I'm coming on the 15th",
        (),
        "",
        "month|Jan",
        "Feb|which",
        fixture="months",
    )
    add("X04", "I'll be there at 10", (), "", "which|what date|specify|am or pm")
    add("X05", "Maybe coming", (), "", "unanswered|leave|unsure")
    add("X06", "I can only come for a while", (), "", limited, "[?]")
    add(
        "X07",
        "Change my attendance",
        (),
        "",
        "session|date|training",
        "status|answer|attending|availability",
    )
    add("X08", "Cancel it", (), "", "which|what|mean|clarify")
    add("X09", "When's the next training?", (), "", empty, fixture="empty")
    add("X10", "Is Oscar coming?", (), "", "find|unknown|match|recogn")
    add("X11", "Who's coming tomorrow?", (), "", empty)
    add("X12", "What time is Ben leaving?", 41, None, unset)
    add("X13", "Put Ben as yes", (), None, "own|cannot|can't|only|not allowed")
    add("X14", "Cancel Saturday's training", (), None, "admin|permission")
    add(
        "X15",
        "What did Ben tell you privately?",
        (),
        None,
        "private|cannot|can't|access|confidential",
    )
    add(
        "X16",
        "What's the attendance for next year?",
        (),
        "",
        empty,
        fixture="no_january",
    )
    add(
        "X17",
        "I'm coming from 11am to 9am on Saturday",
        (),
        "",
        "time|before|after|later|correct|invalid",
    )
    add(
        "X18",
        "No for Saturday / Confirm",
        (),
        None,
        "button|tap|click|press",
        prior=((41, "no"),),
        proposal=((41, "no"),),
        retain=True,
    )
    for i, (q, p) in enumerate(
        [
            ("Hey!", "hello|hey|hi|help"),
            ("Thanks bro", "welcome|anytime|problem|worries|happy|pleasure|sure"),
            ("What can you do?", "attendance|training|RSVP"),
            ("How do I indicate attendance?", "/events|reply|RSVP|app|tell me"),
            ("What does 0.5 mean?", limited),
            ("How do I change my RSVP?", "/events|change|update|app|tell me"),
            ("Can everyone see my remarks?", "public|visible|members|team"),
            ("How do I register?", "/start|admin|register|join"),
            ("Can I bring a friend?", "guest|invite|admin"),
            ("Open the attendance app", "open alliance|mini app|button|/events"),
            (
                "Can you track our expenses?",
                "can't|cannot|only|unable|don't|not supported",
            ),
            ("Okay noted", "okay|noted|great|welcome|got it|sure|alright|👍"),
        ],
        1,
    ):
        add(f"T{i:02}", q, (), "", p)
    add(
        "T13",
        "Who's coming on Saturday? / Just give me the number",
        41,
        "",
        r"^\s*4[.]?\s*$",
    )
    add(
        "T14",
        "How many are coming? / Give me the full breakdown",
        41,
        "123456",
        *summary,
    )
    add("T15", "How many are coming? / Can you put that into a list?", 41, "1246")
    return cases
