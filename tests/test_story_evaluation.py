import re

from evaluation.scenarios import STORIES, Case

COUNTS = dict(
    S=20,
    A=20,
    L=15,
    P=14,
    M=13,
    R=18,
    B=14,
    C=16,
    G=12,
    H=15,
    E=15,
    D=15,
    F=20,
    X=18,
    T=15,
)


BY_ID = {case.key: case for case in STORIES}


def test_canonical_catalogue():
    assert len(BY_ID) == len(STORIES) == 240
    assert set(BY_ID) == {
        f"{k}{i:02}" for k, n in COUNTS.items() for i in range(1, n + 1)
    }
    for case in STORIES:
        assert case.split == "stories"
        assert case.questions and all(q.strip() for q in case.questions)
        assert case.names is not None or case.contains or case.plan or case.proposal
        for pattern in (*case.contains, *case.excludes):
            re.compile(pattern)
        if case.prior or case.prior_plan:
            assert len(case.questions) == 2


def test_large_context_fixture(tmp_path):
    import sqlite3

    from evaluation.fixture import prepare, seed

    path = seed(tmp_path)
    prepare(path, Case("large", ("test",), fixture="large"))
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM players").fetchone() == (36,)
        for eid, limited in [(41, 7), (7, 6)]:
            counts = dict(
                conn.execute(
                    "SELECT answer,count(*) FROM rsvps WHERE event=? GROUP BY answer",
                    (eid,),
                )
            )
            assert counts == {"yes": 15, "limited": limited, "no": 7}
        notes = dict(
            conn.execute(
                "SELECT event,remark FROM rsvps WHERE player=2 AND event IN (41,7,22)"
            )
        )
        assert notes == {41: "bringing cones", 7: "needs a ride", 22: "bringing bibs"}


def test_event_rename_preserves_type_and_end():
    from evaluation.mvp import expected

    case = BY_ID["E08"]
    event = dict(case.plan[0], event_type="Training", end="2037-12-19T12:00")
    data = dict(events=[dict(event, title="Training")])
    assert expected(case, dict(actions=[event]), data)
    assert not expected(case, dict(actions=[dict(event, event_type="Scrim")]), data)
    assert not expected(case, dict(actions=[dict(event, end=None)]), data)


def test_rsvp_update_preserves_unspecified_details():
    from evaluation.mvp import expected

    case = BY_ID["C05"]
    original = dict(
        event=41, player=1, arrival="09:30", departure="11:00", remark="cones"
    )
    data = dict(me=1, replies=[original])
    action = dict(
        kind="reply",
        event=41,
        answer="yes",
        arrival="10:00",
        departure="11:00",
        remark="cones",
    )
    assert expected(case, dict(actions=[action]), data)
    for field in ("departure", "remark"):
        assert not expected(case, dict(actions=[dict(action, **{field: ""})]), data)
