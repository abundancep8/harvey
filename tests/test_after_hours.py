"""The after_hours preset: law firms whose Google listing isn't open 24 hours.

Google Places (New) is mocked throughout; every business here is fictional.
"""

import os
import tempfile
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio

from harvey.collectors import discover as D
from harvey.config import EnvConfig, load_config
from harvey.signals import seed_signal_catalog
from harvey.state import StateManager


def _point(day, hour, minute=0):
    return {"day": day, "hour": hour, "minute": minute}


WEEKDAYS_9_5 = {
    "periods": [{"open": _point(d, 9), "close": _point(d, 17)} for d in range(1, 6)],
    "weekdayDescriptions": ["Monday: 9:00 AM – 5:00 PM", "Sunday: Closed"],
}
ALWAYS_OPEN = {"periods": [{"open": _point(0, 0)}],
               "weekdayDescriptions": ["Monday: Open 24 hours"]}


def _place(pid, name, hours=None, site=""):
    place = {"id": pid, "displayName": {"text": name},
             "formattedAddress": "1 Example St, Springfield, MO",
             "googleMapsUri": f"https://maps.google.com/?cid={pid}"}
    if site:
        place["websiteUri"] = site
    if hours is not None:
        place["regularOpeningHours"] = hours
    return place


@pytest.mark.parametrize("hours,expected", [
    (None, None),
    ({}, None),
    ({"periods": []}, None),                       # "never open": no usable hours
    (ALWAYS_OPEN, True),                           # Google's documented always-open
    ({"periods": [{"open": _point(1, 0), "close": _point(2, 0)}]}, True),
    ({"periods": [{"open": _point(1, 0), "close": _point(1, 23, 59)}]}, True),
    (WEEKDAYS_9_5, False),
    ({"periods": [{"open": _point(5, 20), "close": _point(6, 2)}]}, False),  # overnight
    ({"periods": [{"open": _point(6, 9), "close": _point(0, 9)}]}, True),     # Sat 9 to Sun 9
])
def test_open_24_hours(hours, expected):
    assert D.open_24_hours(hours) is expected


@pytest_asyncio.fixture
async def state():
    with tempfile.TemporaryDirectory() as tmp:
        sm = StateManager(os.path.join(tmp, "test.db"))
        await sm.init_db()
        await seed_signal_catalog(sm)
        await sm.set_signal_status("FOUND_IN_SERP", "confirmed")
        yield sm


def _mock_places(monkeypatch, pages):
    """Serve ``pages`` in order; record each request."""
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json=pages[len(requests) - 1])

    real = httpx.AsyncClient
    monkeypatch.setattr(D.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("harvey.config.load_env",
                        lambda: EnvConfig(google_places_api_key="fixture-key"))
    return requests


@pytest.mark.asyncio
async def test_run_keeps_only_listings_with_set_hours(state, monkeypatch):
    requests = _mock_places(monkeypatch, [
        {"places": [
            _place("a", "Alpha Law Example", WEEKDAYS_9_5, "https://alpha-law.example"),
            _place("b", "Beta Legal Example", ALWAYS_OPEN, "https://beta-legal.example"),
            _place("c", "Gamma Law Example", None, "https://gamma-law.example"),
        ], "nextPageToken": "page2"},
        {"places": [
            _place("d", "Delta Law Example", WEEKDAYS_9_5),          # no website
            _place("c", "Gamma Law Example", None, "https://gamma-law.example"),  # repeat
        ]},
    ])
    config = load_config()
    queries = D.build_queries(config, cities=["Springfield, MO"], preset="after_hours")
    assert [q.term for q in queries] == ["law firm"]

    report = await D.run_discovery(state, config, "google_places", queries)

    assert report.errors == [] and report.stopped == ""
    assert report.found == 5
    assert report.new_companies == 2
    assert report.no_hours == 1          # counted once, not per search hit
    assert report.open_24h == 1
    assert report.actual_cost == pytest.approx(2 * D.GooglePlaces.PAGE_COST)

    first, second = requests
    assert first.headers["X-Goog-Api-Key"] == "fixture-key"
    assert "places.regularOpeningHours" in first.headers["X-Goog-FieldMask"]
    assert "nextPageToken" in first.headers["X-Goog-FieldMask"]
    assert b'"textQuery":"law firm in Springfield, MO"' in first.content.replace(b": ", b":")
    assert b"page2" in second.content

    # The list is the AFTER_HOURS_GAP cohort, confirmed by running the preset.
    assert D.AFTER_HOURS_SIGNAL in await state.confirmed_signal_codes()
    ids = await state.cohort([D.AFTER_HOURS_SIGNAL])
    size, rows = await state.cohort_companies([D.AFTER_HOURS_SIGNAL], [])
    assert size == 2 and len(ids) == 2
    assert sorted(r["name"] for r in rows) == ["Alpha Law Example", "Delta Law Example"]
    obs = await state.get_observations(signal_code=D.AFTER_HOURS_SIGNAL)
    assert all("9:00 AM" in o["value_text"] for o in obs)


@pytest.mark.asyncio
async def test_missing_key_stops_before_any_call(state, monkeypatch):
    requests = _mock_places(monkeypatch, [])
    monkeypatch.setattr("harvey.config.load_env", lambda: EnvConfig())
    config = load_config()
    report = await D.run_discovery(
        state, config, "google_places",
        D.build_queries(config, cities=["Springfield, MO"], preset="after_hours"))
    assert report.stopped == "not configured"
    assert "GOOGLE_PLACES_API_KEY" in report.errors[0]
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403, 429])
async def test_refused_key_stops_the_run(state, monkeypatch, status):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(status, json={"error": {"message": "fixture_body"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(D.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr("harvey.config.load_env",
                        lambda: EnvConfig(google_places_api_key="fixture-key"))
    report = await D.run_discovery(state, load_config(), "google_places",
                                   [D.DiscoveryQuery(term="law firm", location="A", preset="after_hours"),
                                    D.DiscoveryQuery(term="law firm", location="B", preset="after_hours")])
    assert len(calls) == 1
    assert str(status) in report.stopped
    assert "fixture_body" not in str(report.as_dict())


def test_preset_runs_only_on_google_places():
    assert D.preset_problem("after_hours", "google_places") is None
    assert "google_places" in D.preset_problem("after_hours", "osm")


# ── CLI ──

from harvey.cli import cmd_discover  # noqa: E402


def _args(**over):
    base = dict(provider="", providers=False, estimate=False, city="", depth=30,
                limit=100, max_spend=1.0, no_profile=True, preset="after_hours")
    base.update(over)
    return SimpleNamespace(**base)


def test_cli_without_key_skips_cleanly(monkeypatch, capsys):
    from harvey import config as cfg
    monkeypatch.setattr(cfg, "load_env",
                        lambda: SimpleNamespace(model_dump=lambda: {}))
    monkeypatch.setattr(cfg, "load_config", lambda: pytest.fail("ran past the skip"))
    cmd_discover(_args())                  # returns; no SystemExit
    out = capsys.readouterr().out
    assert "not configured" in out and "skipping" in out
    assert "GOOGLE_PLACES_API_KEY" in out


def test_cli_preset_defaults_to_google_places(monkeypatch):
    from harvey import config as cfg
    monkeypatch.setattr(cfg, "load_env", lambda: SimpleNamespace(
        model_dump=lambda: {"google_places_api_key": "fixture-key"}))

    def _reached():
        raise RuntimeError("reached-load-config")

    monkeypatch.setattr(cfg, "load_config", _reached)
    args = _args()
    with pytest.raises(RuntimeError, match="reached-load-config"):
        cmd_discover(args)
    assert args.provider == "google_places"
