"""Read-only model of the promotion calendar; timestamps are China dates.
Calendar input must be official, ordered, complete exchange sessions with
coverage certified by the caller. This program never contacts a source.
"""
from datetime import date
import json


def eligible_pair(sessions, covered_from, covered_to, completed_through, today,
                  live_signal):
    if not covered_from <= live_signal <= completed_through <= today <= covered_to:
        raise ValueError("calendar or source coverage not proven")
    if sessions != sorted(set(sessions)) or not sessions:
        raise ValueError("invalid session order")
    if not covered_from <= sessions[0] <= live_signal or sessions[-1] > covered_to:
        raise ValueError("calendar does not cover live signal")
    if live_signal not in sessions or completed_through not in sessions:
        raise ValueError("annual calendar and source cutoffs disagree")
    pairs = [(s, e) for s, e in zip(sessions, sessions[1:])
             if s.month != e.month and s <= completed_through and e <= today]
    if not pairs or pairs[-1][0] <= live_signal:
        return None
    s, e = pairs[-1]
    return {"signal": s.isoformat(), "effective": e.isoformat()}


def check_candidate(pair, snapshot):
    if pair is None:
        return False
    return (
        snapshot.get("signal") == pair["signal"]
        and snapshot.get("execution") == pair["effective"]
        and snapshot.get("list_verified") is True
        and snapshot.get("target_verified") is True
        and snapshot.get("names_count") == 20
        and snapshot.get("source_cutoff") == pair["signal"]
    )


if __name__ == "__main__":
    f = date.fromisoformat
    s = list(map(f, ["2026-11-30", "2026-12-01", "2026-12-31", "2027-01-04"]))
    def pair(complete, today, live="2026-11-30", sessions=s):
        return eligible_pair(sessions, f("2026-11-01"), f("2027-01-04"),
                             f(complete), f(today), f(live))
    p = pair("2026-12-31", "2027-01-04")
    assert p == {"signal": "2026-12-31", "effective": "2027-01-04"}
    assert pair("2026-12-31", "2027-01-01") is None
    assert pair("2026-12-01", "2027-01-04") is None
    assert pair("2026-12-31", "2027-01-04", "2026-12-31") is None
    for args in [("2026-12-31", "2027-01-05", "2026-11-30", s),
                 ("2026-12-31", "2027-01-04", "2026-11-30", s[::-1])]:
        try:
            pair(*args)
        except ValueError:
            pass
        else:
            raise AssertionError("untrusted calendar accepted")
    snap = {"signal": p["signal"], "execution": p["effective"],
            "list_verified": True, "target_verified": True, "names_count": 20,
            "source_cutoff": p["signal"]}
    assert check_candidate(p, snap)
    for change in ({"execution": "2027-01-01"}, {"names_count": 19},
                   {"source_cutoff": "2027-01-04"}, {"list_verified": False},
                   {"target_verified": False}):
        assert not check_candidate(p, snap | change)
    print(json.dumps({"fixtureChecksPassed": 12, "mode": "offline_calendar_guard",
                      "calendarSourceConnected": False, "publish": False}))
