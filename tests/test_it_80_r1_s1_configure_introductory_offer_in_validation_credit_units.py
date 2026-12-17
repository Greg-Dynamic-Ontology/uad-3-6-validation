"""IT-80R1S1. Validate approved terms before publishing an introductory offer.

The proposed configuration entry point writes to the same application state
read by signup and registration. No customer is created and no grant is issued.
Seven credits and no expiration are synthetic IT-85 fixture terms only.
"""
import pytest
from fastapi import FastAPI

from app import main
from app.services.customer_invitations import InvalidIntroductoryOffer


def approved_terms():
    return {
        "version": "it80-test-v1",
        "grant_credits": 7,
        "eligibility": "verified_appraiser",
        "expiration": "never",
    }


def configure(application, terms):
    publish = getattr(main, "configure_introductory_offer", None)
    assert callable(publish), (
        "IT-80R1S1: expected a server-side configuration entry point "
        "app.main.configure_introductory_offer(application, terms) "
        "that validates terms before publishing them to app.state.introductory_offer"
    )
    publish(application, terms)


def test_it_80_r1_s1_publish_approved_credit_terms():
    application = FastAPI()
    terms = approved_terms()
    configure(application, terms)
    offer = application.state.introductory_offer
    assert type(offer["grant_credits"]) is int
    assert offer["grant_credits"] == 7
    assert offer["eligibility"] == "verified_appraiser"
    assert offer["expiration"] == "never"
    assert offer["version"] == "it80-test-v1"

    # Editing the caller's draft must not alter the already approved version.
    terms["grant_credits"] = 50
    terms["version"] = "draft"
    assert application.state.introductory_offer == approved_terms()
    configure(application, approved_terms())
    assert application.state.introductory_offer == approved_terms()


@pytest.mark.parametrize(
    "field,value",
    [
        ("grant_credits", 0),
        ("grant_credits", -1),
        ("grant_credits", 1.5),
        ("grant_credits", True),
        ("grant_credits", "7"),
        ("eligibility", " "),
        ("expiration", " "),
        ("version", " "),
    ],
)
def test_it_80_r1_s1_reject_invalid_terms(field, value):
    application = FastAPI()
    terms = approved_terms()
    terms[field] = value
    with pytest.raises(InvalidIntroductoryOffer):
        configure(application, terms)
    assert getattr(application.state, "introductory_offer", None) is None


@pytest.mark.parametrize("field", ["grant_credits", "eligibility", "expiration", "version"])
def test_it_80_r1_s1_require_explicit_terms(field):
    application = FastAPI()
    terms = approved_terms()
    del terms[field]
    if field == "grant_credits":
        # A dollar proposal is not an approved quantity of validation credits.
        terms["proposed_value_usd"] = 50
    with pytest.raises(InvalidIntroductoryOffer):
        configure(application, terms)
    assert getattr(application.state, "introductory_offer", None) is None


def test_it_80_r1_s1_keep_version_bound_to_approved_quantity():
    application = FastAPI()
    configure(application, approved_terms())
    changed = dict(approved_terms(), grant_credits=8)
    with pytest.raises(InvalidIntroductoryOffer):
        configure(application, changed)
    assert application.state.introductory_offer == approved_terms()
