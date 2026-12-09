"""Unattended IS-1 checks for snapshot isolation, filtering, and ordering.

Synthetic values below test local state management only. They are not accepted
as evidence of WorkOS authentication. The existing live test remains required.
"""

from types import SimpleNamespace

import pytest

from tests import conftest as shared
from tests import it64_live_auth as auth


BASE = "http://localhost:4000"
PROFILE = {
    "user_account_id": "unit-test-user",
    "hosted_sign_in_hostname": "auth.example.invalid",
}


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(auth, "_SESSION", None)
    monkeypatch.setattr(auth, "_SESSION_KEY", None)


def test_cached_snapshots_are_independent_and_identity_scoped():
    auth._SESSION_KEY = (BASE, PROFILE["user_account_id"])
    auth._SESSION = {
        "cookies": [{"name": "unit-test", "value": "original"}],
        "origins": [],
    }
    first = auth.session_state(PROFILE, BASE)
    first["cookies"][0]["value"] = "mutated"
    second = auth.session_state(PROFILE, BASE)
    assert second["cookies"][0]["value"] == "original"
    assert first is not second
    other = dict(PROFILE, user_account_id="another-unit-user")
    assert auth.session_state(other, BASE) == {"cookies": [], "origins": []}
    assert auth.session_state(PROFILE, "http://localhost:5000") == {
        "cookies": [], "origins": [],
    }


def test_snapshot_excludes_application_mutations_and_unrelated_origins():
    state = {
        "cookies": [
            {"name": "wos_session", "domain": "localhost", "value": "synthetic"},
            {"name": "test_marker", "domain": "localhost", "value": "test"},
            {"name": "provider", "domain": "auth.example.invalid", "value": "synthetic"},
            {"name": "unrelated", "domain": "other.invalid", "value": "test"},
        ],
        "origins": [
            {"origin": BASE, "localStorage": [{"name": "test", "value": "test"}]},
            {"origin": "https://auth.example.invalid", "localStorage": []},
            {"origin": "https://other.invalid", "localStorage": []},
        ],
    }
    response = SimpleNamespace(
        status=200, json=lambda: {"user_account_id": PROFILE["user_account_id"]}
    )
    page = SimpleNamespace(context=SimpleNamespace(
        request=SimpleNamespace(get=lambda *args, **kwargs: response),
        storage_state=lambda: state,
    ))
    auth.remember_session(page, PROFILE, BASE)
    cached = auth.session_state(PROFILE, BASE)
    assert [item["name"] for item in cached["cookies"]] == ["wos_session", "provider"]
    assert [item["origin"] for item in cached["origins"]] == [
        "https://auth.example.invalid"
    ]
    state["cookies"][0]["value"] = "changed-after-capture"
    assert auth.session_state(PROFILE, BASE)["cookies"][0]["value"] == "synthetic"


def test_non_authentication_failure_does_not_request_another_sign_in():
    response = SimpleNamespace(status=503)
    page = SimpleNamespace(context=SimpleNamespace(
        request=SimpleNamespace(get=lambda *args, **kwargs: response)
    ))
    # No goto method exists: any attempted fallback would fail this test.
    with pytest.raises(pytest.fail.Exception, match="not an instruction"):
        auth.sign_in(page, PROFILE, BASE)


def test_session_fixture_discards_authentication_on_teardown():
    fixture = shared.discard_regression_authentication_after_session.__wrapped__()
    next(fixture)
    auth._SESSION = {"cookies": [], "origins": []}
    auth._SESSION_KEY = (BASE, PROFILE["user_account_id"])
    with pytest.raises(StopIteration):
        next(fixture)
    assert auth._SESSION is None
    assert auth._SESSION_KEY is None


def test_collection_preserves_all_nodes_and_runs_logout_last():
    paths = [
        "test_it_75_r2_s1_sign_out_from_customer_account_page.py",
        "test_it_66_br2_s1_submit_report_and_inspect_first_actionable_result.py",
        "test_it_66_r2_s2_close_new_cycle_on_first_passing_result.py",
        "test_it_66_r1_s1_reach_account_validation_after_sign_in.py",
        "test_it_66_r1_s4_reject_cycle_request_without_account_authorization.py",
    ]
    items = [SimpleNamespace(nodeid="tests/" + name + "::case", keywords={}) for name in paths]
    original = list(items)
    config = SimpleNamespace(getoption=lambda name: False)
    shared.pytest_collection_modifyitems(config, items)
    assert items == [original[3], original[1], original[2], original[4], original[0]]
    assert {id(item) for item in items} == {id(item) for item in original}
