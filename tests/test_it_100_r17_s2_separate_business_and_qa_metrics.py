"""IT-100R17S2: reporting must not mix customer operations and QA.

Use already attributed submission/reporting facts, not a simulated purchase
or a guessed price per credit. Origin is the durable server classification
from IT-100R14. Revenue amounts represent the ledger-attributed contribution
in cents for each submission (zero for a covered resubmission). Timing
values represent recorded measurements, not fabricated completion times.

The reporting boundary receives the mixed facts in memory and a trusted
authorization callback; no live services, payments, or databases are used.
"""
from copy import deepcopy

import pytest

from app.services import account_cycle_validation as cycles


REVIEWER = "authorized-qa-reviewer"
PERMISSION = "inspect_qa_metrics"
BUILD_A = "candidate-a"
BUILD_B = "candidate-b"


def _reporting_inputs():
    def record(name, origin, build, cents, duration, outcome, **extra):
        return {
            "validation_submission_id": name,
            "origin": origin,
            "build": build,
            "revenue_cents": cents,
            "currency": "USD",
            "duration_seconds": duration,
            "outcome": outcome,
            **extra,
        }

    rows = [
        # Every accepted customer submission counts, including the covered
        # resubmission and the accepted one that has no final measurement.
        record("customer-new", "CUSTOMER", BUILD_A, 2500, 2.0, "PASS"),
        record("customer-correction", "CUSTOMER", BUILD_B, 0, 6.0, "FAIL"),
        record("customer-pending", "CUSTOMER", BUILD_B, 0, None, "PENDING"),
        # Deliberately nonzero synthetic money amounts and conspicuous
        # durations make any accidental inclusion in business metrics visible.
        record("manual-qa", "QA_MANUAL", BUILD_A, 10000, 100.0, "PASS"),
        record("deployment-failure", "DEPLOYMENT_TEST", BUILD_A, 20000, 120.0, "FAIL",
               reason="Expected finding was absent."),
        record("regression-pass", "REGRESSION_TEST", BUILD_B, 30000, 200.0, "PASS"),
        record("developer-failure", "DEVELOPER_TEST", BUILD_B, 40000, 400.0, "FAIL",
               reason="Unexpected finding at reviewed occurrence."),
        # An accepted QA submission blocked before final evidence is not a
        # completed constraint failure and has no finished timing. An unfunded
        # refusal (IT-100R16S2) would not be an accepted submission at all.
        record("deployment-blocked", "DEPLOYMENT_TEST", BUILD_B, 0, None, "BLOCKED"),
        # Legacy or unclassified evidence cannot be silently promoted to
        # CUSTOMER or assigned a made-up QA origin (IT-100R14).
        record("unknown-origin", "UNCLASSIFIED", BUILD_A, 50000, 500.0, "PASS"),
        record("legacy-origin", None, BUILD_B, 60000, 600.0, "FAIL"),
    ]
    del rows[-1]["origin"]
    return rows


def test_separate_business_and_qa_metrics():
    submissions = _reporting_inputs()
    original = deepcopy(submissions)

    # R17S1 provides the QA case drill-down, but the application still
    # needs the operational reporting boundary described by R17S2.
    customer_metrics = getattr(cycles, "customer_submission_metrics", None)
    qa_metrics = getattr(cycles, "qa_submission_metrics", None)
    assert callable(customer_metrics) and callable(qa_metrics), (
        "IT-100R17S2: provide separate customer and authorized QA metrics "
        "over the server-attributed submission evidence."
    )

    business = customer_metrics(submissions=submissions)
    assert business["submission_count"] == 3, (
        "Only explicitly CUSTOMER submissions contribute to customer volume."
    )
    assert business["currency"] == "USD"
    assert "by_build" not in business, "QA history does not belong in customer metrics."
    assert business["revenue_cents"] == 2500, (
        "Synthetic test money must not contribute to customer revenue."
    )
    latency = business["latency"]
    assert latency["count"] == 2, "Only completed customer measurements contribute."
    assert latency["minimum_seconds"] == 2.0
    assert latency["maximum_seconds"] == 6.0
    assert latency["mean_seconds"] == 4.0

    # Authorization is a current trusted service decision, not a role or
    # boolean supplied by the requester. Check before reading QA evidence.
    grants = {(REVIEWER, PERMISSION)}
    checked = []

    def authorize(actor_id, permission):
        checked.append((actor_id, permission))
        return (actor_id, permission) in grants

    class UnreadableWithoutAuthorization:
        def __iter__(self):
            raise AssertionError("QA evidence was accessed before authorization.")

    with pytest.raises(PermissionError):
        qa_metrics(submissions=UnreadableWithoutAuthorization(),
                   reviewer_id="customer-only", authorize=authorize)
    assert checked == [("customer-only", PERMISSION)]

    qa = qa_metrics(submissions=submissions, reviewer_id=REVIEWER, authorize=authorize)
    assert checked[-1] == (REVIEWER, PERMISSION)
    groups = qa["by_build"]
    assert set(groups) == {BUILD_A, BUILD_B}
    assert groups[BUILD_A]["submission_count"] == 2
    assert groups[BUILD_B]["submission_count"] == 3

    expected_timing = {
        BUILD_A: {
            "manual-qa": ("QA_MANUAL", 100.0),
            "deployment-failure": ("DEPLOYMENT_TEST", 120.0),
        },
        BUILD_B: {
            "regression-pass": ("REGRESSION_TEST", 200.0),
            "developer-failure": ("DEVELOPER_TEST", 400.0),
        },
    }
    expected_failures = {
        BUILD_A: {
            "deployment-failure": ("DEPLOYMENT_TEST", "Expected finding was absent."),
        },
        BUILD_B: {
            "developer-failure": ("DEVELOPER_TEST", "Unexpected finding at reviewed occurrence."),
        },
    }
    for build, group in groups.items():
        timing = group["timing_history"]
        assert len(timing) == len(expected_timing[build])
        assert {
            item["validation_submission_id"]: (item["origin"], item["duration_seconds"])
            for item in timing
        } == expected_timing[build]
        failures = group["failure_history"]
        assert len(failures) == len(expected_failures[build])
        assert all(item["outcome"] == "FAIL" for item in failures)
        assert {
            item["validation_submission_id"]: (item["origin"], item["reason"])
            for item in failures
        } == expected_failures[build]

    grants.clear()
    with pytest.raises(PermissionError):
        qa_metrics(submissions=UnreadableWithoutAuthorization(),
                   reviewer_id=REVIEWER, authorize=authorize)
    assert checked[-1] == (REVIEWER, PERMISSION), "A revoked grant must be rechecked."
    assert submissions == original, "Reporting must not modify the ledger or timing evidence."
