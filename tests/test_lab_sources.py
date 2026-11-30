import pytest

from conftest import load_fixture
from kalshi_edge_lab import http, store
from kalshi_edge_lab.sources import exchange_public as ex
from kalshi_edge_lab.sources import nhl_schedule, odds_api


def test_exchange_refuses_private_paths():
    for path in [
        "/portfolio/orders",
        "/portfolio/balance",
        "/markets/X/orders",
        "/communications/rfqs",
        "/exchange/status",
    ]:
        with pytest.raises(ValueError):
            ex._get(path)


def test_exchange_allows_public_paths(monkeypatch):
    seen = []
    monkeypatch.setattr(ex, "get_json", lambda url, **kw: seen.append(url) or {})
    ex._get("/markets/KXNHLGAME-26DEC06WPGANA-WPG/orderbook")
    ex._get("/series/KXNHLGAME/markets/T/candlesticks", {"start_ts": 1})
    ex._get("/historical/markets", {"limit": 1})
    assert all(u.startswith(ex.BASE) for u in seen) and len(seen) == 3


def test_parse_nhl_event():
    codes = ex.KALSHI_NHL_CODES
    assert ex.parse_nhl_event("KXNHLGAME-26NOV29VANBOS", codes) == ("2026-11-29", "VAN", "BOS")
    assert ex.parse_nhl_event("KXNHLGAME-26DEC06LAVGK", codes) == ("2026-12-06", "LAK", "VGK")
    assert ex.parse_nhl_event("KXNHLGAME-26DEC06NJTB", codes) == ("2026-12-06", "NJD", "TBL")
    assert ex.parse_nhl_event("KXNHLGAME-garbage", codes) is None


def test_book_summary_and_snapshot():
    book = {
        "orderbook_fp": {
            "yes_dollars": [["0.40", "10"], ["0.43", "5"], ["0.30", "100"]],
            "no_dollars": [["0.55", "7"]],
        }
    }
    s = ex.book_summary(book)
    assert s["best_yes_bid"] == 0.43 and s["yes_depth_5c"] == 15
    assert s["best_no_bid"] == 0.55 and s["no_depth_5c"] == 7

    candles = [
        {
            "end_period_ts": 100,
            "yes_bid": {"close_dollars": "0.40"},
            "yes_ask": {"close_dollars": "0.42"},
        },
        {
            "end_period_ts": 200,
            "yes_bid": {"close_dollars": "0.45"},
            "yes_ask": {"close_dollars": "0.47"},
        },
        {
            "end_period_ts": 300,
            "yes_bid": {"close_dollars": "0.90"},
            "yes_ask": {"close_dollars": "0.92"},
        },
        {
            "end_period_ts": 150,
            "yes_bid": {"close_dollars": "0.00"},
            "yes_ask": {"close_dollars": "1.00"},
        },
    ]
    snap = ex.snapshot_before_close(candles, 250)
    assert snap == {"ts": 200, "yes_bid": 0.45, "yes_ask": 0.47}
    assert ex.snapshot_before_close(candles, 50) is None


def test_one_per_event_picks_home_side():
    rows = [
        {"ticker": "KXNHLGAME-26NOV29VANBOS-VAN", "event_ticker": "KXNHLGAME-26NOV29VANBOS"},
        {"ticker": "KXNHLGAME-26NOV29VANBOS-BOS", "event_ticker": "KXNHLGAME-26NOV29VANBOS"},
        {"ticker": "KXNHLGAME-26NOV29TBLA-LA", "event_ticker": "KXNHLGAME-26NOV29TBLA"},
        {"ticker": "KXNBAGAME-X-B", "event_ticker": "KXNBAGAME-X"},
        {"ticker": "KXNBAGAME-X-A", "event_ticker": "KXNBAGAME-X"},
    ]
    picked = sorted(r["ticker"] for r in ex.one_per_event(rows))
    assert picked == ["KXNBAGAME-X-A", "KXNHLGAME-26NOV29TBLA-LA", "KXNHLGAME-26NOV29VANBOS-BOS"]


def test_odds_missing_key(monkeypatch):
    monkeypatch.delenv("ODDS_API_KEY", raising=False)
    with pytest.raises(odds_api.MissingKey, match="the-odds-api.com"):
        odds_api.fetch_odds("NHL")


def test_odds_flatten_and_save():
    events = load_fixture("odds_nhl_h2h.json")
    rows = odds_api.flatten(events, "NHL", pulled_at="2026-11-30T15:05:00+00:00")
    assert len(rows) == 5
    conn = store.connect(":memory:")
    assert odds_api.save_lines(conn, rows) == 5
    assert len(odds_api.latest_lines(conn, "NHL")) == 5


def test_redact_hides_keys():
    url = "https://api.the-odds-api.com/v4/sports/x/odds?apiKey=SECRET123&regions=us"
    out = http.redact(url)
    assert "SECRET123" not in out and "regions=us" in out


def test_cache_never_contains_key(tmp_path, monkeypatch):
    class Resp:
        headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return b'{"ok": 1}'

    monkeypatch.setattr(http.urllib.request, "urlopen", lambda req, timeout: Resp())
    http.get_json("https://example.test/x", params={"apiKey": "SECRET123"}, cache_dir=tmp_path)
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    assert "SECRET123" not in files[0].name and "SECRET123" not in files[0].read_text()


def test_team_name_matching():
    names = {"MTL": "Montréal Canadiens", "BOS": "Boston Bruins", "UTA": "Utah Mammoth"}
    assert nhl_schedule.abbrev_for("Montreal Canadiens", names) == "MTL"
    assert nhl_schedule.abbrev_for("Boston Bruins", names) == "BOS"
    assert nhl_schedule.abbrev_for("Utah Mammoth", names) == "UTA"
    assert nhl_schedule.abbrev_for("Nowhere Team", names) is None
