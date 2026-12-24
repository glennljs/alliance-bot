import asyncio
import base64
import json
import threading
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from conftest import act, create, login

from alliance import sheets
from alliance.chat import manual, process_one
from alliance.cli import seed
from alliance.core import DB, Problem
from alliance.sheet_matrix import batch, matrix


def test_sheet_credential_precedence(cfg, monkeypatch):
    cfg.google_spreadsheet_id = "test"
    cfg.google_sheet_id = 0
    cfg.google_service_account_base64 = cfg.google_service_account_file = ""
    assert not cfg.sheets_enabled
    file_loader = Mock()
    info_loader = Mock()
    monkeypatch.setattr(sheets.Credentials, "from_service_account_file", file_loader)
    monkeypatch.setattr(sheets.Credentials, "from_service_account_info", info_loader)
    info = {"type": "service_account", "private_key": "first\nsecond"}
    encoded = base64.b64encode(json.dumps(info).encode()).decode()
    cfg.google_service_account_base64 = encoded
    assert cfg.sheets_enabled and encoded not in repr(cfg)
    cfg.google_service_account_file = "fallback.json"
    assert sheets.load_credentials(cfg) is info_loader.return_value
    info_loader.assert_called_once_with(info, scopes=[sheets.SCOPE])
    for invalid in ("secret!", "e30=", "bm90IGpzb24="):
        cfg.google_service_account_base64 = invalid
        with pytest.raises(
            sheets.SheetSetupError, match="GOOGLE_SERVICE_ACCOUNT_BASE64"
        ) as error:
            sheets.load_credentials(cfg)
        assert invalid not in str(error.value)
    file_loader.assert_not_called()
    cfg.google_service_account_base64 = ""
    assert cfg.sheets_enabled
    assert sheets.load_credentials(cfg) is file_loader.return_value
    file_loader.assert_called_once_with("fallback.json", scopes=[sheets.SCOPE])


def enable(db):
    db.cfg.google_sheet_id = 0
    db.cfg.google_spreadsheet_id = "test"
    db.cfg.google_service_account_file = "fake.json"


def values(rows):
    return [[next(iter(c["userEnteredValue"].values())) for c in row] for row in rows]


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
async def test_publish_diagnostics_are_safe_and_level_filtered(
    api, monkeypatch, capsys, level
):
    from alliance.logging import application_logging

    db = api.db
    enable(db)
    db.cfg.google_spreadsheet_id = "PRIVATE_SPREADSHEET"
    db.cfg.google_service_account_file = "/PRIVATE_CREDENTIAL_PATH"
    async with db.transaction() as tx:
        await tx.identify(11, "PRIVATE_NAME")
    upload = Mock()
    monkeypatch.setattr(sheets, "upload", upload)
    with application_logging(level):
        assert await sheets.publish_once(db) == 0
        output = capsys.readouterr().err
        assert (
            "Sheets upload started: first=true forced=false retry=false" in output
        ) == (level == "DEBUG")
        assert ("Sheets publish recorded: outcome=published failures=0" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output
        assert await sheets.publish_once(db) == 0
        output = capsys.readouterr().err
        assert ("Sheets publish skipped: reason=unchanged" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output
        upload.assert_called_once()
        async with db.transaction() as tx:
            await tx.run(
                "INSERT INTO sheet_requests SELECT id,0 FROM players WHERE tg=11"
            )
        upload.side_effect = TimeoutError("PRIVATE_REQUEST_URL")
        assert await sheets.publish_once(db) == 1
        output = capsys.readouterr().err
        assert (
            "Sheets upload started: first=false forced=true retry=false" in output
        ) == (level == "DEBUG")
        assert ("Sheets publish recorded: outcome=failed failures=1" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output
        upload.side_effect = None
        assert await sheets.publish_once(db) == 0
        output = capsys.readouterr().err
        assert (
            "Sheets upload started: first=false forced=false retry=true" in output
        ) == (level == "DEBUG")
        assert ("Sheets publish recorded: outcome=published failures=0" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output


async def test_fixture_and_destination(api, monkeypatch):
    enable(api.db)
    seed(api.db.cfg)
    upload = Mock()
    monkeypatch.setattr(sheets, "upload", upload)
    await sheets.publish_once(api.db)
    rendered = upload.call_args.args[1]
    rows = values(rendered[0])
    assert len(rows[0]) == 13 and "Players · 80" in rows[0][0]
    assert rows[1][1:] == [48] * 12
    assert rows[2][1:] == [8] * 12
    assert rows[3][1:] == [16] * 12
    assert [
        row[1]["userEnteredFormat"]["numberFormat"]["pattern"]
        for row in rendered[0][1:4]
    ] == ['0" (24F / 24M)"', '0" (0F / 8M)"', '0" (8F / 8M)"']
    assert any("0.5\nLight drills only" in row for row in rows)
    requests = batch(0, rendered, "today", {"rowCount": 20, "columnCount": 8})
    grid = requests[0]["updateSheetProperties"]["properties"]["gridProperties"]
    assert grid["columnCount"] == 13 and grid["rowCount"] == len(rows)
    assert requests[1]["updateCells"]["range"] == {"sheetId": 0}
    await sheets.publish_once(api.db)
    upload.assert_called_once()
    api.db.cfg.google_sheet_id = 1
    await sheets.publish_once(api.db)
    assert upload.call_count == 2 and upload.call_args.args[-1]


def test_history_and_literal_cells():
    player = dict(id=1, role="member", gender="Female", groups=[], name="=1+2")
    guest = dict(player, id=2, role="guest", events=[2])
    history = dict(players=[dict(player, gender="Women")], groups=[], estimated=True)
    events = [
        dict(id=i, start=f"2030-0{i}-01T09:00", title="Practice", cancelled=i == 3)
        for i in (1, 2, 3)
    ]
    events[0]["history"] = history
    reply = dict(
        player=1,
        event=1,
        answer="limited",
        arrival="09:30",
        departure="11:00",
        remark="=SUM(A1)",
    )
    data = dict(
        players=[player, guest],
        groups=[],
        events=events,
        replies=[reply],
        settings=dict(grouping="gender"),
    )
    rendered = matrix(data, "2030-02", "https://example.com/#gid=0")
    rows = values(rendered[0])
    assert "Estimated roster" in rows[0][1]
    assert rows[1] == ["Attending", 1, 0]
    assert rows[3] == ["Unanswered", 0, 2]
    assert (
        rendered[0][1][1]["userEnteredFormat"]["numberFormat"]["pattern"]
        == '0" (1F / 0M)"'
    )
    assert (
        rendered[0][3][2]["userEnteredFormat"]["numberFormat"]["pattern"]
        == '0" (2F / 0M)"'
    )
    assert rows[4] == ["Female · 2", 1, 0]
    assert rows[5] == ["=1+2", "0.5\nFrom 9:30am · Until 11am\n=SUM(A1)", "—"]
    assert rows[6] == ["=1+2", "·", "—"]
    assert "formulaValue" not in json.dumps(rendered)
    guest["gender"] = "Unspecified"
    data["settings"]["grouping"] = "name"
    rows = matrix(data, "2030-02", "")[0]
    assert (
        rows[3][2]["userEnteredFormat"]["numberFormat"]["pattern"]
        == '0" (1F / 0M / 1U)"'
    )
    assert values(rows)[4] == ["Female", 1, 0]
    data["events"] = []
    assert values(matrix(data, "2030-03", "")[0])[-2] == ["=1+2"]


async def test_rollback_and_concurrent_publish(api, monkeypatch):
    db = api.db
    enable(db)
    owner = await login(api, 11)
    db.sheet_changed.clear()
    with pytest.raises(ValueError):
        async with db.transaction() as tx:
            await tx.run("INSERT INTO groups(name) VALUES('rollback')")
            raise ValueError()
    assert not db.sheet_changed.is_set()
    event = await create(api, owner)
    assert db.sheet_changed.is_set()
    started = threading.Event()
    release = threading.Event()
    calls = []

    def upload(cfg, rendered, *args):
        calls.append(values(rendered[0]))
        started.set()
        assert release.wait(5)

    monkeypatch.setattr(sheets, "upload", upload)
    task = asyncio.create_task(sheets.publisher(db))
    try:
        assert await asyncio.to_thread(started.wait, 2)
        response = await act(
            api, owner, "reply", event=event, event_version=1, version=0, answer="yes"
        )
        assert response.is_success and db.sheet_changed.is_set()
        release.set()
        async with asyncio.timeout(3):
            while True:
                async with db.transaction() as tx:
                    if await tx.one(
                        "SELECT 1 FROM sheet_sync WHERE revision=published"
                    ):
                        break
                await asyncio.sleep(0.01)
        assert [r[1][1] for r in calls] == [0, 1]
    finally:
        release.set()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_retry_restart_force_and_alerts(api, monkeypatch):
    db = api.db
    enable(db)
    owner = await login(api, 11)
    event = await create(api, owner)
    upload = Mock()
    monkeypatch.setattr(sheets, "upload", upload)
    await sheets.publish_once(db)
    async with db.transaction() as tx:
        with pytest.raises(Problem):
            await manual(tx, {"role": "member"}, {"text": "/sync", "callback": None})
        msg = dict(tg=11, name="Owner", text="/sync", callback=None)
        await tx.run("INSERT INTO updates(id,payload) VALUES(1,?)", json.dumps(msg))
    await process_one(db)
    await sheets.publish_once(db)
    assert upload.call_count == 2
    assert (await act(api, owner, "cancel", event=event, version=1)).is_success
    upload.side_effect = TimeoutError("sensitive")
    for failures in range(1, 7):
        assert await sheets.publish_once(db) == failures
    restarted = DB(db.cfg)
    upload.side_effect = None
    try:
        await sheets.publish_once(restarted)
    finally:
        await restarted.engine.dispose()
    assert len(upload.call_args.args[1][2]) == 0
    async with db.transaction() as tx:
        messages = [
            json.loads(r["body"])["text"]
            for r in await tx.rows("SELECT body FROM deliveries ORDER BY id")
        ]
        assert len(messages) == 4
        assert "published" in messages[1] and "TimeoutError" in messages[2]
        assert "sensitive" not in messages[2] and "published" in messages[3]
        assert await tx.one(
            "SELECT 1 FROM sheet_sync WHERE failures=0 AND revision=published"
        )


def test_initial_publish_and_protected_tab_zero(cfg, monkeypatch):
    cfg.google_sheet_id = 0
    cfg.google_spreadsheet_id = "test"
    credentials = Mock(service_account_email="bot@example.com")
    monkeypatch.setattr(
        sheets.Credentials, "from_service_account_file", Mock(return_value=credentials)
    )
    session = Mock()
    monkeypatch.setattr(sheets, "AuthorizedSession", lambda _: nullcontext(session))
    tab = {
        "properties": {
            "sheetId": 0,
            "title": "Sheet1",
            "gridProperties": {"rowCount": 100, "columnCount": 26},
        }
    }
    metadata = Mock()
    metadata.json.return_value = {"sheets": [tab]}
    contents = Mock()
    contents.json.return_value = {"valueRanges": [{"values": [["existing tracker"]]}]}
    session.get.side_effect = [metadata, contents, metadata, contents, metadata]
    data = dict(players=[], events=[], replies=[], settings=dict(grouping="name"))
    rendered = matrix(data, "2030-01", "")
    with pytest.raises(sheets.SheetSetupError):
        sheets.upload(cfg, rendered, "now", True)
    session.post.assert_not_called()
    contents.json.return_value = {"valueRanges": [{}]}
    sheets.upload(cfg, rendered, "now", True)
    requests = session.post.call_args.kwargs["json"]["requests"]
    protection = requests[-1]["addProtectedRange"]["protectedRange"]
    assert protection["range"] == {"sheetId": 0}
    assert protection["editors"] == {"users": ["bot@example.com"]}
    tab["protectedRanges"] = [{"range": {}, "requestingUserCanEdit": True}]
    sheets.upload(cfg, rendered, "now", False)
    assert all(
        "addProtectedRange" not in r
        for r in session.post.call_args.kwargs["json"]["requests"]
    )


@pytest.mark.parametrize("stage", ["freeze_due", "load_team", "matrix", "digest"])
async def test_preparation_failure_and_recovery(api, monkeypatch, stage):
    db = api.db
    enable(db)
    await login(api, 11)
    upload = Mock()
    monkeypatch.setattr(sheets, "upload", upload)
    await sheets.publish_once(db)
    async with db.transaction() as tx:
        owner = await tx.one("SELECT * FROM players WHERE tg=11")
        await manual(tx, owner, {"text": "/sync", "callback": None})

    def fail(*args, **kwargs):
        raise ValueError("sensitive")

    with monkeypatch.context() as patch:
        patch.setattr(sheets, stage, fail)
        for failures in range(1, 6):
            assert await sheets.publish_once(db) == failures
    upload.assert_called_once()
    assert await sheets.publish_once(db) == 0
    assert upload.call_count == 2
    async with db.transaction() as tx:
        messages = [
            json.loads(r["body"])["text"]
            for r in await tx.rows("SELECT body FROM deliveries ORDER BY id")
        ]
        assert len(messages) == 3
        assert all("ValueError" in m and "sensitive" not in m for m in messages[:2])
        assert "published" in messages[2]
        assert await tx.one(
            "SELECT 1 FROM sheet_sync WHERE failures=0 AND published=revision"
        )


async def test_month_rollover_during_upload(api, monkeypatch):
    db = api.db
    enable(db)
    clock = Mock()
    clock.now.return_value = sheets.datetime(2030, 12, 31, 23, 59, tzinfo=db.cfg.zone)
    january = sheets.datetime(2031, 1, 1, tzinfo=db.cfg.zone)
    monkeypatch.setattr(sheets, "datetime", clock)
    months = []

    def render(data, local_time, destination):
        months.append(local_time[:7])
        return [local_time]

    def upload(*args):
        clock.now.return_value = january

    monkeypatch.setattr(sheets, "matrix", render)
    monkeypatch.setattr(sheets, "upload", upload)
    task = asyncio.create_task(sheets.publisher(db))
    try:
        async with asyncio.timeout(3):
            while len(months) < 2:
                await asyncio.sleep(0.01)
        assert months == ["2030-12", "2031-01"]
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_event_visibility_and_next_cutoff(api):
    owner = await login(api, 11)
    await create(api, owner, "09")
    await create(api, owner, 10)
    await create(api, owner, 11)
    db = api.db
    async with db.transaction() as tx:
        await tx.run("UPDATE events SET end='2030-01-01T12:00' WHERE id=1")
        data = {}
        await sheets.load_team(tx, data)

    start = sheets.datetime(2030, 1, 1, 9, 30, tzinfo=db.cfg.zone)
    assert await sheets.next_refresh(db, start) == start.replace(hour=10, minute=0)
    assert await sheets.next_refresh(db, start.replace(hour=11)) == start.replace(
        hour=12, minute=0
    )

    rendered = matrix(data, "2030-01-01T10:00", "https://example.com/#gid=0")
    assert rendered[3] == [False, True, False]
    requests = batch(0, rendered, "now", {"rowCount": 1000, "columnCount": 6})
    changes = [
        r["updateDimensionProperties"]
        for r in requests
        if "updateDimensionProperties" in r
    ]
    assert [
        (
            c["range"]["startIndex"],
            c["range"]["endIndex"],
            c["properties"]["hiddenByUser"],
        )
        for c in changes
        if c["fields"] == "hiddenByUser"
    ] == [(1, 2, False), (2, 3, True), (3, 4, False), (4, 6, False)]
    past = matrix(data, "2030-01-01T12:00", "")
    assert all(past[3])
    assert "No upcoming events" in values(past[0])[0][0]
    data["events"][-1]["start"] = "2030-01-02T11:00"
    moved = matrix(data, "2030-01-01T12:00", "https://example.com/#gid=0")
    assert moved[3] == [True, True, False]
    assert moved[0][0][0]["userEnteredFormat"]["textFormat"]["link"]["uri"].endswith(
        "&range=D1"
    )
