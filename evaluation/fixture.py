"""No app startup or delivery worker. Every conversation gets its own database copy."""

import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

from alliance.core import Settings

LOCAL = "2037-12-14T08:00"
NAMES = ["Alex", "Ben", "Chloe", "Daniel Koh", "Daniel Tan", "Jay"]
EVENTS = [
    (62, "2037-11-07T09:00", "Training", "West Park", 0),
    (19, "2037-11-14T09:00", "Training", "West Park", 0),
    (83, "2037-12-15T09:00", "Training", "Secret Lake", 1),
    (41, "2037-12-19T09:00", "Training", "North Field", 0),
    (7, "2037-12-20T14:00", "Training", "South Field", 0),
    (93, "2037-12-23T19:00", "Scrimmage", "East Field", 0),
    (22, "2037-12-26T09:00", "Training", "West Park", 0),
    (58, "2038-01-02T09:00", "Training", "East Field", 0),
]
ANSWERS = {
    62: "yy---",
    19: "yyl--",
    41: "ylny-y",
    7: "yy-ny",
    93: "-y---",
    22: "-yyy-",
    58: "y-y-y",
}


def url(path):
    return f"sqlite+aiosqlite:///{path}"


def seed(folder):
    path = folder / "seed.db"
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        check=True,
        cwd=Path(__file__).resolve().parents[1],
        env=dict(os.environ, DATABASE_URL=url(path)),
    )
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.executemany(
                "INSERT INTO events(id,start,title,location,cancelled,version) VALUES(?,?,?,?,?,1)",
                EVENTS,
            )
            conn.execute(
                "UPDATE reminder_settings SET chat=-90000,title='Test team',connected=1"
            )
            conn.execute("UPDATE events SET event_type='Scrim' WHERE id=93")
            conn.executemany(
                "INSERT INTO players(id,tg,name,role) VALUES(?,?,?,?)",
                [
                    (i, 80000 + i, n, "guest" if i == 6 else "member")
                    for i, n in enumerate(NAMES, 1)
                ],
            )
            conn.execute(
                "INSERT INTO invites(event,player,digest) VALUES(41,6,'synthetic')"
            )
            conn.execute("INSERT INTO groups VALUES(1,'Seniors'),(2,'Juniors')")
            conn.execute(
                "INSERT INTO memberships SELECT id,CASE WHEN id<4 THEN 1 ELSE 2 END FROM players WHERE id<=5"
            )
            for eid, answers in ANSWERS.items():
                for pid, value in enumerate(answers, 1):
                    if value != "-":
                        conn.execute(
                            "INSERT INTO rsvps VALUES(?,?,?,?,?,?,1)",
                            (
                                eid,
                                pid,
                                dict(y="yes", l="limited", n="no")[value],
                                "09:45" if value == "l" else "",
                                "",
                                "PRIVATE_CANARY",
                            ),
                        )
    finally:
        conn.close()
    return path


def config(seed_path, case_path):
    shutil.copyfile(seed_path, case_path)
    return Settings(
        _env_file=None,
        database_url=url(case_path),
        telegram_bot_token="1234:unused",
        telegram_webhook_secret="x" * 32,
        public_base_url="https://example.invalid",
        owner_telegram_id=89999,
        timezone="Asia/Singapore",
    )


def prepare(path, case):
    """Apply a scenario's preconditions only to its disposable database copy."""
    with sqlite3.connect(path) as conn:
        if case.role == "admin":
            conn.execute("UPDATE players SET role='admin' WHERE id=1")
            conn.execute(
                "INSERT INTO players(id,tg,name,role) VALUES(7,80007,'Morgan','pending')"
            )
            conn.execute(
                """INSERT INTO registrations(player,name,aliases,gender,status,version)
                   VALUES(7,'Morgan','[]','Male','submitted',1)"""
            )
        f = case.fixture
        if f == "earlier_scrim":
            conn.execute("UPDATE events SET start='2037-12-18T19:00' WHERE id=93")
            f = "times"
        if f in ("declined", "limited", "times", "mine"):
            conn.execute(
                "UPDATE rsvps SET answer=?,arrival=?,departure=?,remark=? WHERE event=41 AND player=1",
                (
                    "no" if f == "declined" else "limited" if f == "limited" else "yes",
                    "09:30" if f == "times" else "",
                    "11:00" if f == "times" else "",
                    "bringing bibs" if f == "mine" else "",
                ),
            )
        elif f == "mixed_audience":
            conn.execute("DELETE FROM rsvps WHERE player=3 AND event=41")
        elif f == "large":
            names = (
                "Ari Bo Elias Dee Finn Gia Ian Hana Jo Kai Lara Max Kira Leo Mina "
                "Omar Pia Nora Quinn Rui Sam Tom Sasha Uma Will Xiu Yara Vera Zane Zoe"
            ).split()
            for n, name in enumerate(names):
                pid = 7 + n
                conn.execute(
                    "INSERT INTO players(id,tg,name,role) VALUES(?,?,?,'member')",
                    (pid, 80000 + pid, name),
                )
                for event, offset in ((41, 0), (7, 1)):
                    status = ("yes", "no", "limited", "yes", None)[(n + offset) % 5]
                    if status:
                        conn.execute(
                            "INSERT INTO rsvps VALUES(?,?,?,?,?,?,?)",
                            (
                                event,
                                pid,
                                status,
                                ("09:45" if event == 41 else "14:45")
                                if status == "limited"
                                else "",
                                "",
                                "",
                                1,
                            ),
                        )
            conn.executemany(
                "UPDATE rsvps SET remark=? WHERE event=? AND player=?",
                [
                    ("bringing cones", 41, 2),
                    ("away", 41, 3),
                    ("needs a ride", 7, 2),
                    ("bringing bibs", 22, 2),
                ],
            )
        elif f == "departure":
            conn.execute(
                "UPDATE rsvps SET answer='limited',departure='10:30' WHERE event=41 AND player=3"
            )
        elif f == "notes":
            conn.execute(
                "UPDATE rsvps SET remark=CASE WHEN player=2 THEN 'bringing cones' ELSE '' END"
            )
        elif f in ("double", "months", "last_week"):
            starts = {
                "double": ["2037-12-19T16:00"],
                "months": ["2038-01-15T09:00", "2038-02-15T09:00"],
                "last_week": ["2037-12-12T09:00"],
            }[f]
            for i, start in enumerate(starts, 84):
                conn.execute(
                    "INSERT INTO events(id,start,title,location,cancelled,version) VALUES(?,?,'Training','Park',0,1)",
                    (i, start),
                )
            if f == "last_week":
                conn.execute(
                    "INSERT INTO rsvps SELECT 84,player,answer,arrival,departure,remark,version FROM rsvps WHERE event=62"
                )
        elif f in ("empty", "no_january"):
            conn.execute(
                "UPDATE events SET cancelled=1 WHERE start>=?",
                (LOCAL if f == "empty" else "2038",),
            )
        elif f:
            raise ValueError(f)
    conn.close()
