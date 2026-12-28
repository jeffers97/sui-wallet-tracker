from contextlib import closing

import pytest

import sui_wallet_tracker as app

OLD, NEW = "0x" + "a" * 64, "0x" + "b" * 64


class FakeResponse:
    def __init__(self, body, status_code=200):
        self.body, self.status_code = body, status_code

    def json(self):
        return self.body

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), 0

    def post(self, *args, **kwargs):
        self.calls += 1
        return self.responses.pop(0)


def test_checkpoints_are_spread_across_the_epoch():
    epoch = app.Epoch(1, "", 100, 199)
    assert app.pick_checkpoints(epoch, 4) == [112, 137, 162, 187]
    assert app.pick_checkpoints(app.Epoch(1, "", 5, 7), 10) == [5, 6, 7]


def test_new_wallets_are_counted_and_cached(monkeypatch, tmp_path):
    epoch = app.Epoch(9, "2026-01-02T00:05:00.000Z", 1, 100)
    times = {OLD: "2025-06-01T00:00:00Z", NEW: "2026-01-02T08:00:00.123Z"}
    monkeypatch.setattr(app, "fetch_epoch", lambda session, epoch_id: epoch)
    monkeypatch.setattr(app, "fetch_senders", lambda session, checkpoints: {OLD, NEW})
    monkeypatch.setattr(app, "fetch_first_seen", lambda session, wallets: {w: times[w] for w in wallets})
    with closing(app.open_database(tmp_path / "test.db")) as database:
        day = app.measure_day(None, database, 9, 10)
        assert day == app.Day(9, "2026-01-02", 10, 2, 1, 50.0)
        monkeypatch.setattr(app, "fetch_epoch", lambda *args: pytest.fail("should use the saved day"))
        assert app.measure_day(None, database, 9, 10) == day


def test_no_data_is_an_error_not_a_number(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "fetch_epoch", lambda *args: app.Epoch(9, "2026-01-02T00:05:00Z", 1, 100))
    monkeypatch.setattr(app, "fetch_senders", lambda *args: set())
    with closing(app.open_database(tmp_path / "test.db")) as database, pytest.raises(app.SuiError):
        app.measure_day(None, database, 9, 10)


def test_busy_server_is_retried(monkeypatch):
    monkeypatch.setattr(app.time, "sleep", lambda seconds: None)
    session = FakeSession(FakeResponse({}, 429), FakeResponse({"data": {"ok": 1}}))
    assert app.query_sui(session, "{}") == {"ok": 1}
    assert session.calls == 2


def test_graphql_errors_are_raised():
    with pytest.raises(app.SuiError, match="bad query"):
        app.query_sui(FakeSession(FakeResponse({"errors": [{"message": "bad query"}]})), "{}")


def test_csv():
    assert app.to_csv([app.Day(9, "2026-01-02", 10, 2, 1, 50.0)]) == (
        "epoch,date,checkpoints_sampled,wallets_sampled,new_wallets,new_share_pct\n9,2026-01-02,10,2,1,50.0\n"
    )


def test_upload_needs_a_key(monkeypatch):
    monkeypatch.delenv("DUNE_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        app.main(["--dune-table", "x"])
