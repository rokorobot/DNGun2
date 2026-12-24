from fastapi.testclient import TestClient

from backend.app.main import create_app


def test_no_approved_profile_returns_controlled_error(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = client.post("/offers", json={"name": "RobotStore.app"}).json()

    response = client.post(f"/offers/{offer['id']}/fit/prospects")

    assert response.status_code == 409
    assert response.json()["detail"] == "Approved offer profile required"


def test_fit_calculation_ranks_matching_segment_higher(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    strong = client.post(
        "/prospects",
        json={
            "company_name": "Warehouse Automation Co",
            "segment": "AI_AUTOMATION",
            "contact_path": "Founder LinkedIn",
        },
    ).json()
    weak = client.post(
        "/prospects",
        json={"company_name": "SEO Content Shop", "segment": "SEO"},
    ).json()

    fits = client.post(f"/offers/{offer['id']}/fit/prospects").json()
    ranked = {fit["prospect_id"]: fit for fit in fits}

    assert ranked[strong["id"]]["segment_fit_score"] > ranked[weak["id"]]["segment_fit_score"]
    assert fits[0]["prospect_id"] == strong["id"]


def test_fit_calculation_rewards_matching_signals(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    prospect = client.post(
        "/prospects",
        json={"company_name": "Robot Distributor", "segment": "AI_AUTOMATION"},
    ).json()
    client.post(
        f"/prospects/{prospect['id']}/signals",
        json={"signal_type": "Robotics hiring", "tier": 1, "score": 5},
    )

    fit = client.post(f"/offers/{offer['id']}/fit/prospects").json()[0]

    assert fit["prospect_id"] == prospect["id"]
    assert fit["signal_fit_score"] >= 18
    assert fit["total_fit_score"] >= 40
    assert any("Robotics hiring" in item for item in fit["explanation"])


def test_disqualifier_overrides_decision(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    prospect = client.post(
        "/prospects",
        json={"company_name": "Bad Fit Robotics", "segment": "AI_AUTOMATION"},
    ).json()
    client.post(
        f"/prospects/{prospect['id']}/signals",
        json={"signal_type": "Disqualifier: no budget", "tier": 1, "score": 5},
    )

    fit = client.post(f"/offers/{offer['id']}/fit/prospects").json()[0]

    assert fit["decision"] == "DISQUALIFIED"
    assert fit["total_fit_score"] == 0


def test_registered_disqualifier_without_substring_overrides_decision(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    prospect = client.post(
        "/prospects",
        json={"company_name": "Low Value Robotics", "segment": "AI_AUTOMATION"},
    ).json()
    # "Low client value" is a registered disqualifier in disqualifiers.yaml
    client.post(
        f"/prospects/{prospect['id']}/signals",
        json={"signal_type": "Low client value", "tier": 1, "score": 5},
    )

    fit = client.post(f"/offers/{offer['id']}/fit/prospects").json()[0]

    assert fit["decision"] == "DISQUALIFIED"
    assert fit["total_fit_score"] == 0
    assert "Disqualified: Expected client value is too low for pilot economics." in fit["explanation"][0]



def test_get_returns_ranked_fits(tmp_path):
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    first = client.post(
        "/prospects",
        json={"company_name": "Robot Distributor", "segment": "AI_AUTOMATION"},
    ).json()
    client.post(
        f"/prospects/{first['id']}/signals",
        json={"signal_type": "Robotics hiring", "tier": 1, "score": 5},
    )
    client.post(
        "/prospects",
        json={"company_name": "General SEO", "segment": "SEO"},
    )

    client.post(f"/offers/{offer['id']}/fit/prospects")
    fits = client.get(f"/offers/{offer['id']}/fit/prospects").json()

    assert len(fits) == 2
    assert fits[0]["total_fit_score"] >= fits[1]["total_fit_score"]
    assert fits[0]["prospect_id"] == first["id"]


def _approved_robotics_offer(client: TestClient) -> dict:
    offer = client.post("/offers", json={"name": "RobotStore.app"}).json()
    proposal = client.post(
        f"/offers/{offer['id']}/evaluate",
        json={"mode": "DETERMINISTIC"},
    ).json()
    client.post(f"/offers/{offer['id']}/proposals/{proposal['id']}/approve")
    return offer


def test_signal_fit_needs_the_whole_signal_name_not_one_shared_word():
    """RobotStore.app run (2026-12-24): a note mentioning "robotics" earned the
    tier-1 "Robotics hiring" signal, and seed "Hiring SDR" did too."""
    from app.offer_fit import _signal_fit
    from app.schemas import Signal

    class _Profile:
        signalProfiles = [
            type("S", (), {"signal_name": "Robotics hiring", "rationale": "Hiring indicates budget.", "tier": 1})(),
            type("S", (), {"signal_name": "Fundraising", "rationale": "Fresh capital.", "tier": 2})(),
        ]

    def sig(signal_type, notes=None):
        return Signal(id="S", prospect_id="P", signal_type=signal_type, tier=2, score=3,
                      notes=notes, created_at="2026-12-24T00:00:00+00:00")

    assert _signal_fit(_Profile, [sig("Fundraising", "Swiss robotics startup raised $6M")], []) == 12
    assert _signal_fit(_Profile, [sig("Hiring SDR")], []) == 0
    assert _signal_fit(_Profile, [sig("Hiring", "Hiring robotics engineers")], []) == 18


def test_fit_recalculation_replaces_existing_fits(tmp_path):
    """Recalculating crashed with a UNIQUE constraint error once fits existed."""
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    offer = _approved_robotics_offer(client)
    client.post("/prospects", json={"company_name": "Robot Distributor", "segment": "AI_AUTOMATION"})

    first = client.post(f"/offers/{offer['id']}/fit/prospects")
    second = client.post(f"/offers/{offer['id']}/fit/prospects")

    assert first.status_code == 200 and second.status_code == 200
    assert len(client.get(f"/offers/{offer['id']}/fit/prospects").json()) == 1


def test_duplicate_domain_offer_is_rejected(tmp_path):
    """RobotStore.app existed three times, splitting profiles and fits."""
    client = TestClient(create_app(tmp_path / "fit.sqlite3"))
    first = client.post("/offers", json={"name": "RobotStore.app"})
    again = client.post("/offers", json={"name": " robotstore.APP "})

    assert first.status_code == 201
    assert again.status_code == 409
    assert first.json()["id"] in again.json()["detail"]
