"""Review browser isolation separately from cookie scope and other release checks.

Proposed review_browser_isolation receives the release owner's trust decision.
A passing review clears only this check. It does not authorize deployment.
"""
import pytest

from app import railway_routing


@pytest.mark.parametrize("trust,blocked", [
    pytest.param(None, True, id="unreviewed"),
    pytest.param(False, True, id="below-production-standards"),
    pytest.param(True, False, id="meets-production-standards"),
])
def test_review_the_residual_same_origin_risk_before_release(trust, blocked):
    review = getattr(railway_routing, "review_browser_isolation", None)
    assert callable(review), "Missing shared-origin release review"

    # Explicit and implicit HTTPS port 443 identify the same origin.
    for qa_url in ("https://dynamicontology.com/uad-qa", "https://dynamicontology.com:443/uad-qa"):
        result = review(
            production_url="https://dynamicontology.com/uad",
            qa_url=qa_url,
            production_cookie_path="/uad",
            qa_cookie_path="/uad-qa",
            qa_trusted_to_production_standards=trust,
        )
        assert result.scripts_share_origin is True
        assert result.cookie_paths_provide_isolation is False
        assert result.release_blocked is blocked