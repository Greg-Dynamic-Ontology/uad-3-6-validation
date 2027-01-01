"""Durable account cycles around the existing validation lifecycle workers."""

from contextlib import closing
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sqlite3
from threading import RLock
from types import SimpleNamespace
from uuid import uuid4
from xml.etree import ElementTree as ET

from app.models.validation import ValidationRun
from app.services import pending_submissions
from app.services.validation import NAMESPACE

from rdflib import Graph, RDF, RDFS

from app.adapters.customer_validation_store import CustomerValidationStore
from app.models.validation import ValidationRequest
from app.services import validation_cycles as lifecycle
from app.services.gse_constraint_sources import (
    CFG,
    APP_CONFIGURATION_TYPE,
    read_active_compliance_workbook_rows,
)
from app.services.required_data import ROOT, load_required_rules
from app.services.validation import validation_service
from app.services.validation_credits import (
    ValidationCreditLot,
    consume_validation_credit,
)
from app.services.xml_schema_validator import (
    UAD36_SCHEMA_PATH,
    UAD36_SCHEMA_VERSION,
)


_ENGINE_LOCK = RLock()


def now():
    return datetime.now(timezone.utc)


def encoded(value):
    return json.dumps(
        value,
        default=lambda item: (
            item.isoformat() if isinstance(item, datetime) else asdict(item)
        ),
    )


# Origin is a property of the accepted submission, not an authorization
# or billing decision. Only the host's authenticated identity and deployment
# configuration may supply the inputs to this classification.
_HUMAN_SUBMISSION_ORIGINS = {
    "production": "CUSTOMER",
    "qa": "QA_MANUAL",
    "development": "DEVELOPER_TEST",
}
_SERVICE_SUBMISSION_ORIGINS = {
    ("qa", "UAD_DEPLOYMENT_TEST_RUNNER"): "DEPLOYMENT_TEST",
    ("test", "UAD_REGRESSION_TEST_RUNNER"): "REGRESSION_TEST",
}


def _submission_attribution(actor_id, service_identity=None):
    if not isinstance(actor_id, str) or not actor_id.strip():
        raise ValueError("An authenticated submission actor is required.")
    environment = os.environ.get("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower()
    if service_identity is None:
        # An absent or unrecognized environment must not confer test status.
        origin = _HUMAN_SUBMISSION_ORIGINS.get(environment, "CUSTOMER")
        actor_type = "human"
    else:
        if not isinstance(service_identity, str) or service_identity != actor_id:
            raise ValueError("The service identity must match the authenticated actor.")
        origin = _SERVICE_SUBMISSION_ORIGINS.get((environment, service_identity))
        if origin is None:
            raise ValueError("The service identity is not valid for this environment.")
        actor_type = "service"
    return {"origin": origin, "actor_id": actor_id, "actor_type": actor_type}


def _completed_metric_duration(submission):
    """Return an observed finite duration, never a pending or blocked interval."""
    value = submission.get("duration_seconds")
    if submission.get("outcome") not in ("PASS", "FAIL") or type(value) not in (int, float):
        return None
    try:
        duration = float(value)
    except OverflowError:
        return None
    return duration if math.isfinite(duration) and duration >= 0 else None


def customer_submission_metrics(*, submissions):
    """Aggregate accepted CUSTOMER submissions from trusted reporting inputs.

    Each row represents one accepted submission, with its durable origin,
    already attributed USD ledger contribution and recorded timing evidence.
    This is a read-only projection, not a revenue recognition or billing rule.
    """
    count = 0
    revenue = 0
    durations = []
    for submission in submissions:
        if submission.get("origin") != _HUMAN_SUBMISSION_ORIGINS["production"]:
            # Explicit inclusion: neither test nor unattributed records may
            # contribute, regardless of their reported money or timing values.
            continue
        cents = submission.get("revenue_cents")
        if type(cents) is not int or submission.get("currency") != "USD":
            raise ValueError("Customer revenue requires USD ledger-attributed cents")
        count += 1
        revenue += cents
        measurement = _completed_metric_duration(submission)
        if measurement is not None:
            durations.append(measurement)

    measured = len(durations)
    return {
        "submission_count": count,
        "currency": "USD",
        "revenue_cents": revenue,
        "latency": {
            "count": measured,
            "minimum_seconds": min(durations) if measured else None,
            "maximum_seconds": max(durations) if measured else None,
            "mean_seconds": math.fsum(value / measured for value in durations)
            if measured else None,
        },
    }


def qa_submission_metrics(*, submissions, reviewer_id, authorize):
    """Inspect test timing and failure evidence after a trusted access check.

    The caller supplies authenticated identity, a current server-side
    authorization check, and normalized accepted submission evidence. No
    customer, monetary, credential, or report payload fields are copied.
    """
    if (not isinstance(reviewer_id, str) or not reviewer_id.strip()
            or not callable(authorize)
            or authorize(reviewer_id, "inspect_qa_metrics") is not True):
        raise PermissionError("QA metrics inspection is not authorized")

    test_origins = (set(_HUMAN_SUBMISSION_ORIGINS.values())
                    | set(_SERVICE_SUBMISSION_ORIGINS.values()))
    test_origins.discard(_HUMAN_SUBMISSION_ORIGINS["production"])
    by_build = {}
    for submission in submissions:
        origin = submission.get("origin")
        if not isinstance(origin, str) or origin not in test_origins:
            continue
        build = submission.get("build")
        submission_id = submission.get("validation_submission_id")
        if (not isinstance(build, str) or not build.strip()
                or not isinstance(submission_id, str) or not submission_id.strip()):
            raise ValueError("QA metrics require a recorded build and submission identity")

        group = by_build.setdefault(build, {
            "submission_count": 0, "timing_history": [], "failure_history": [],
        })
        group["submission_count"] += 1
        identity = {"validation_submission_id": submission_id, "origin": origin}
        measurement = _completed_metric_duration(submission)
        if measurement is not None:
            group["timing_history"].append({**identity, "duration_seconds": measurement})
        if submission.get("outcome") == "FAIL":
            # A blocked or unreceived result is not a completed constraint failure.
            reason = submission.get("reason")
            group["failure_history"].append({
                **identity, "outcome": "FAIL",
                "reason": reason if isinstance(reason, str) else None,
            })
    return {"by_build": by_build}


def current_coverage():
    """Identify the governed schema and selected workbook coverage."""
    configuration = ROOT / "config/configuration.ttl"
    graph = Graph().parse(configuration, format="turtle")
    application = tuple(graph.subjects(RDF.type, APP_CONFIGURATION_TYPE))
    if len(application) != 1:
        raise ValueError("One governed application configuration is required.")
    sources = tuple(graph.objects(application[0], CFG.activeComplianceSource))
    if len(sources) != 1:
        raise ValueError("One active constraint source is required.")

    source = read_active_compliance_workbook_rows(
        configuration_path=configuration
    )
    digest = sha256(source.workbook_path.read_bytes()).hexdigest()
    supported = load_required_rules()
    rule_ids = sorted({row["Message ID"] for row in supported})
    if not rule_ids or any(
        Path(row["_source_document"]).resolve()
        != source.workbook_path.resolve()
        for row in supported
    ):
        raise ValueError(
            "The engine's loaded rules do not match the selected governed source."
        )

    return {
        "schema": {
            "version": UAD36_SCHEMA_VERSION,
            "sha256": sha256(UAD36_SCHEMA_PATH.read_bytes()).hexdigest(),
            "source_document": str(UAD36_SCHEMA_PATH),
        },
        "constraint_sets": [
            {
                "constraint_set_id": str(sources[0]),
                "version": "sha256:" + digest,
                "source_document": str(source.workbook_path),
                "source_sha256": digest,
                "worksheet": source.worksheet_name,
                "label": str(graph.value(sources[0], RDFS.label) or sources[0]),
                "evaluated_rule_ids": rule_ids,
                "supported_rule_count": len(rule_ids),
                "published_row_count": len(source.rows),
            }
        ],
        "evaluation_scope": {
            "engine": "app.services.validation.ValidationService.validate",
            "xml_check": "Governed XSD assessment and selected workbook rules",
            "full_xsd_validation_performed": True,
            "shacl_validation_performed": False,
            "business_rules": "Only the explicitly listed supported workbook rules",
        },
    }


def _usage(db, grant):
    completed = db.execute(
        """SELECT COUNT(*) FROM cv_results r JOIN cv_entitled_cycles c USING(cycle_id)
           WHERE c.entitlement_id=?
             AND json_extract(r.document, '$.validation_run.data_validation_stage') = 'COMPLETED'""",
        (grant["entitlement_id"],),
    ).fetchone()[0]
    limit = grant["initial_validation_limit"] + grant["resubmission_limit"]
    return {
        "entitlement_id": grant["entitlement_id"],
        "policy_id": grant["policy_id"],
        "completed_count": completed,
        "remaining_included_validations": limit - completed,
    }


ADDRESS_VERSION = "IT-87-address-v1"


class AddressConflict(ValueError):
    """A linked revision needs subject address correction."""


def _subject_hash(content, version):
    if version != ADDRESS_VERSION:
        raise ValueError("Unsupported subject address normalization version.")
    try:
        root = ET.fromstring(content.decode("utf-8-sig"))
    except (ET.ParseError, UnicodeError) as error:
        raise ValueError("Cannot verify the subject property.") from error
    ns = {"u": NAMESPACE}
    subjects = root.findall(".//u:PROPERTY[@ValuationUseType='SubjectProperty']", ns)
    if len(subjects) != 1:
        raise AddressConflict("Exactly one subject property with one primary address is required.")
    subject = subjects[0]
    groups = subject.findall("u:ADDITIONAL_ADDRESSES", ns)
    alternates = subject.findall("u:ADDITIONAL_ADDRESSES/u:ADDITIONAL_ADDRESS", ns)
    if len(groups) > 1 or len(alternates) > 8 or subject.findall("u:ADDITIONAL_ADDRESS", ns):
        raise AddressConflict("Use one alternate address list with at most eight addresses.")
    addresses = subject.findall("u:ADDRESS", ns)
    if len(addresses) != 1 or not addresses[0].findtext(f"{{{NAMESPACE}}}AddressLineText", "").strip():
        raise AddressConflict("An unambiguous subject address is required.")
    # Preserve field names and multiplicity, ignoring case, spacing and field order.
    fields = sorted(
        (node.tag, " ".join((node.text or "").casefold().split()))
        for node in addresses[0].iter() if node is not addresses[0]
    )
    canonical = json.dumps([version, fields], separators=(",", ":"))
    return sha256(canonical.encode("utf-8")).hexdigest()


def _revision_cycle(db, account_id, entitlement_id, content):
    # Caller holds BEGIN IMMEDIATE until the new running attempt is committed.
    grant = db.execute(
        """SELECT * FROM cv_validation_entitlements WHERE account_id=?
           AND entitlement_id=? AND reversed_at IS NULL AND policy_id='IT-87'""",
        (account_id, entitlement_id),
    ).fetchone()
    if not grant:
        raise ValueError("No matching active entitlement for this account.")
    if _usage(db, grant)["remaining_included_validations"] <= 0:
        raise ValueError("Allowance exhausted. Authorize a new paid validation.")
    version = grant["address_normalization_version"]
    expected = grant["subject_address_hash"]
    if version is None and expected is None:
        # Legacy grants keep their original XML comparison without rewriting history.
        original = db.execute(
            "SELECT content FROM cv_submissions WHERE cycle_id=? ORDER BY rowid LIMIT 1",
            (grant["initial_cycle_id"],),
        ).fetchone()
        if not original:
            raise ValueError("Original subject address unavailable.")
        version = "IT-87-address-v1"
        expected = _subject_hash(original[0], version)
    if not expected or expected != _subject_hash(content, version):
        raise AddressConflict("The subject address requires review before resubmission.")
    open_cycle = None
    for row in db.execute(
        """SELECT c.cycle_id, a.state FROM cv_entitled_cycles c
           JOIN account_validation_cycles a ON a.validation_cycle_id=c.cycle_id
           WHERE c.entitlement_id=? AND a.customer_account_id=?""",
        (entitlement_id, account_id),
    ):
        repo = Repository(db, row["cycle_id"])
        if repo.get_active_for_cycle(row["cycle_id"]):
            raise ValueError("An execution is already in progress for this entitlement.")
        if row["state"] == "open":
            open_cycle = repo.get_by_id(row["cycle_id"])
    return open_cycle


@dataclass(frozen=True)
class CreditBalance:
    purchased: int
    complimentary: int
    unclassified: int
    expired_complimentary: int = 0

    @property
    def available(self):
        return self.purchased + self.complimentary + self.unclassified


def _classified_lots(db, account_id):
    """Read availability and origin together, preserving existing lot order."""
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' "
        "AND name IN ('cv_credit_lots','cv_credit_history')"
    )}
    if "cv_credit_lots" not in tables:
        return
    if "cv_credit_history" not in tables:
        # Older stores may have balances without issuance history.
        yield from db.execute(
            "SELECT lot_id, account_id, payment_id, remaining, NULL FROM cv_credit_lots "
            "WHERE account_id=? AND remaining>0 ORDER BY rowid", (account_id,),
        )
        return

    # Remaining already includes consumption. Group history before joining so
    # multiple events cannot multiply a balance. Restrictions apply to whole lots.
    as_of = now()
    rows = db.execute(
        """WITH events AS (
               SELECT json_extract(document, '$.lot_id') AS lot_id,
                      json_extract(document, '$.kind') AS kind,
                      json_extract(document, '$.expires_at') AS expires_at
               FROM cv_credit_history
               WHERE json_extract(document, '$.customer_account_id') = :account
           ), facts AS (
               SELECT lot_id,
                      MAX(kind IN ('credit_lot_held', 'credit_lot_expired',
                                    'credit_lot_removed')) AS blocked,
                      MAX(kind = 'purchased_credits_issued') AS purchased,
                      MAX(kind = 'introductory_credits_granted') AS complimentary,
                      MIN(CASE WHEN kind = 'introductory_credits_granted'
                               THEN expires_at END) AS expires_at
               FROM events WHERE lot_id IS NOT NULL
               GROUP BY lot_id
           )
           SELECT l.lot_id, l.account_id, l.payment_id, l.remaining,
                  CASE WHEN f.purchased AND NOT f.complimentary THEN 'purchased'
                       WHEN f.complimentary AND NOT f.purchased THEN 'complimentary'
                  END, f.expires_at
           FROM cv_credit_lots l LEFT JOIN facts f ON f.lot_id = l.lot_id
           WHERE l.account_id = :account AND l.remaining > 0
             AND COALESCE(f.blocked, 0) = 0
           ORDER BY l.rowid""",
        {"account": account_id},
    )
    for row in rows:
        # Use aware timestamps: SQLite date rounding loses subsecond boundaries.
        deadline = row[5]
        if deadline is not None and as_of >= datetime.fromisoformat(deadline):
            yield (*row[:4], "expired_complimentary")
        else:
            yield row[:5]


def _available_lots(db, account_id):
    for lot in _classified_lots(db, account_id):
        if lot[4] != "expired_complimentary":
            yield lot


def _select_credit_lot(db, payer_id):
    """IT-80R3S2: rank eligible lots inside the existing debit transaction."""
    policy = os.getenv("UAD_CREDIT_CONSUMPTION_ORDER")
    if policy is None:
        return next(_available_lots(db, payer_id), None)
    if policy == "purchased_first":
        priority = {"purchased": 0, "complimentary": 1}
    elif policy == "complimentary_first":
        priority = {"complimentary": 0, "purchased": 1}
    else:
        raise ValueError("Invalid credit consumption order.")

    # min retains insertion order for ties. Older lots with no known origin
    # remain usable after both explicitly classified origins.
    return min(
        _available_lots(db, payer_id),
        key=lambda lot: priority.get(lot[4], 2),
        default=None,
    )


def account_credit_balance(db, account_id):
    """IT-80R3S1: classify by recorded issuance, never by payment ID format."""
    totals = {"purchased": 0, "complimentary": 0, "unclassified": 0,
              "expired_complimentary": 0}
    for _, _, _, remaining, origin in _classified_lots(db, account_id):
        totals[origin or "unclassified"] += remaining
    return CreditBalance(**totals)


class RunnerScopeDenied(RuntimeError):
    """An authenticated QA runner requested a cycle outside its ownership."""


def _runner_owned_cycle(db, cycle_id, account_id, actor_id):
    """Require a service-created cycle containing only its attributed submissions."""
    return db.execute(
        """SELECT v.document
           FROM cv_cycles v JOIN account_validation_cycles c
             ON c.validation_cycle_id=v.cycle_id
           WHERE v.cycle_id=? AND c.customer_account_id=?
             AND json_extract(v.document, '$.actor_id')=?
             AND EXISTS (SELECT 1 FROM cv_submissions s WHERE s.cycle_id=v.cycle_id)
             AND NOT EXISTS (
                 SELECT 1 FROM cv_submissions s
                 WHERE s.cycle_id=v.cycle_id AND (
                     json_extract(s.document, '$.actor_id') IS NOT ?
                     OR json_extract(s.document, '$.actor_type') IS NOT 'service'
                     OR json_extract(s.document, '$.origin') IS NOT 'DEPLOYMENT_TEST'
                 )
             )""",
        (cycle_id, account_id, actor_id, actor_id),
    ).fetchone()


def _audit_runner_operation(db, event_type, account_id, actor_id):
    db.execute(
        "INSERT INTO entry_audit (event_type, customer_account_id, actor_id) VALUES (?, ?, ?)",
        (event_type, account_id, actor_id),
    )


class CycleStore:
    def __init__(self, store=None):
        self.store = store or CustomerValidationStore()

    def initialize(self):
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS cv_cycles (
                    cycle_id TEXT PRIMARY KEY
                        REFERENCES account_validation_cycles(validation_cycle_id),
                    document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cv_requests (
                    account_id TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    cycle_id TEXT NOT NULL REFERENCES cv_cycles(cycle_id),
                    PRIMARY KEY(account_id, request_key));
                CREATE TABLE IF NOT EXISTS cv_submissions (
                    submission_id TEXT PRIMARY KEY,
                    cycle_id TEXT NOT NULL REFERENCES cv_cycles(cycle_id),
                    document TEXT NOT NULL,
                    content BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS cv_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    cycle_id TEXT NOT NULL REFERENCES cv_cycles(cycle_id),
                    document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cv_results (
                    result_id TEXT PRIMARY KEY,
                    cycle_id TEXT NOT NULL REFERENCES cv_cycles(cycle_id),
                    run_id TEXT NOT NULL UNIQUE,
                    document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cv_result_reviewers (
                    result_id TEXT NOT NULL REFERENCES cv_results(result_id) ON DELETE CASCADE,
                    user_account_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    PRIMARY KEY (result_id, user_account_id));
                CREATE TABLE IF NOT EXISTS cv_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    cycle_id TEXT NOT NULL REFERENCES cv_cycles(cycle_id),
                    kind TEXT NOT NULL,
                    document TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS cv_credit_lots (
                    lot_id TEXT PRIMARY KEY,
                    account_id TEXT NOT NULL
                        REFERENCES entry_accounts(customer_account_id),
                    payment_id TEXT NOT NULL,
                    remaining INTEGER NOT NULL CHECK(remaining >= 0));
                CREATE TABLE IF NOT EXISTS cv_validation_entitlements (
                    entitlement_id TEXT PRIMARY KEY NOT NULL,
                    account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    initial_cycle_id TEXT NOT NULL UNIQUE REFERENCES cv_cycles(cycle_id),
                    credit_lot_id TEXT NOT NULL REFERENCES cv_credit_lots(lot_id),
                    policy_id TEXT NOT NULL,
                    initial_validation_limit INTEGER NOT NULL CHECK(initial_validation_limit > 0),
                    resubmission_limit INTEGER NOT NULL CHECK(resubmission_limit >= 0),
                    authorized_at TEXT NOT NULL,
                    reversed_at TEXT);
                CREATE TABLE IF NOT EXISTS cv_address_conflicts (
                    account_id TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    entitlement_id TEXT NOT NULL REFERENCES cv_validation_entitlements(entitlement_id),
                    rejected_at TEXT NOT NULL,
                    resolved_submission_id TEXT,
                    PRIMARY KEY(account_id, request_key));
                CREATE TABLE IF NOT EXISTS cv_successor_cycles (
                    cycle_id TEXT PRIMARY KEY REFERENCES cv_cycles(cycle_id),
                    entitlement_id TEXT NOT NULL REFERENCES cv_validation_entitlements(entitlement_id));
                CREATE INDEX IF NOT EXISTS cv_successor_entitlement
                    ON cv_successor_cycles(entitlement_id);
                CREATE VIEW IF NOT EXISTS cv_entitled_cycles AS
                    SELECT initial_cycle_id AS cycle_id, entitlement_id
                    FROM cv_validation_entitlements
                    UNION ALL SELECT cycle_id, entitlement_id FROM cv_successor_cycles;
                CREATE TABLE IF NOT EXISTS cv_pending_outcomes (
                    account_id TEXT NOT NULL, request_key TEXT NOT NULL,
                    attempt_id TEXT NOT NULL UNIQUE REFERENCES cv_attempts(attempt_id),
                    document TEXT NOT NULL, PRIMARY KEY(account_id, request_key));
                CREATE TABLE IF NOT EXISTS cv_credit_history (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document TEXT NOT NULL);
            """)
            # Serialize discovery and addition for concurrent first requests.
            db.execute("BEGIN IMMEDIATE")
            pending_submissions.initialize_pending(db)
            columns = {row[1] for row in db.execute("PRAGMA table_info(cv_validation_entitlements)")}
            for column in ("address_normalization_version", "subject_address_hash"):
                if column not in columns:
                    db.execute(f"ALTER TABLE cv_validation_entitlements ADD COLUMN {column} TEXT")

    def available_credits(self, account_id):
        with self.store.connection() as db:
            return account_credit_balance(db, account_id).available

    def detail(self, cycle_id, account_id, *, reviewer_id=None):
        with self.store.connection() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master "
                "WHERE type='table' AND name='cv_cycles'"
            ).fetchone():
                return None

            db.execute("BEGIN")
            owned = db.execute(
                "SELECT 1 FROM account_validation_cycles "
                "WHERE validation_cycle_id=? AND customer_account_id=?",
                (cycle_id, account_id),
            ).fetchone()
            if not owned:
                return None

            row = db.execute(
                "SELECT document FROM cv_cycles WHERE cycle_id=?",
                (cycle_id,),
            ).fetchone()
            if not row:
                return None

            cycle = json.loads(row[0])
            if reviewer_id is not None:
                # Check the current result in the same snapshot as the account and cycle.
                if not db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_result_reviewers'"
                ).fetchone() or not db.execute(
                    """SELECT 1 FROM cv_result_reviewers rr
                       JOIN cv_results r ON r.result_id=rr.result_id
                       WHERE rr.user_account_id=? AND r.cycle_id=? AND r.result_id=?""",
                    (reviewer_id, cycle_id, cycle.get("current_validation_result_id")),
                ).fetchone():
                    return None
            submissions = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT document FROM cv_submissions "
                    "WHERE cycle_id=? ORDER BY rowid",
                    (cycle_id,),
                )
            ]
            attempts = [
                json.loads(row[0])
                for row in db.execute(
                    "SELECT document FROM cv_attempts "
                    "WHERE cycle_id=? ORDER BY rowid",
                    (cycle_id,),
                )
            ]
            result = db.execute(
                "SELECT document FROM cv_results WHERE result_id=?",
                (cycle.get("current_validation_result_id"),),
            ).fetchone()
            events = [
                (row[0], json.loads(row[1]))
                for row in db.execute(
                    "SELECT kind,document FROM cv_events "
                    "WHERE cycle_id=? ORDER BY event_id",
                    (cycle_id,),
                )
            ]
            grant = None
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='cv_entitled_cycles'").fetchone():
                grant = db.execute(
                    """SELECT e.* FROM cv_entitled_cycles c
                       JOIN cv_validation_entitlements e USING(entitlement_id)
                       WHERE c.cycle_id=? AND e.account_id=? AND e.reversed_at IS NULL""",
                    (cycle_id, account_id),
                ).fetchone()
            return {
                **({"entitlement": _usage(db, grant)} if grant else {}),
                "cycle": cycle,
                "submissions": submissions,
                "attempts": attempts,
                "current_result": json.loads(result[0]) if result else None,
                "history": [
                    event for kind, event in events if kind == "history"
                ],
                "credit_lifecycle_events": [
                    event for kind, event in events if kind == "credit"
                ],
            }

    def qa_runner_detail(self, cycle_id, account_id, *, actor_id, reauthorize):
        """Retrieve only a runner-owned result, with authorization and audit atomically."""
        with self.store.connection() as db:
            # The same transaction serializes grant revocation, ownership
            # verification, the result snapshot and its audit event.
            db.execute("BEGIN IMMEDIATE")
            reauthorize(db)
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_cycles'"
            ).fetchone():
                return None
            row = _runner_owned_cycle(db, cycle_id, account_id, actor_id)
            if row is None:
                return None
            cycle = json.loads(row[0])
            submissions = [
                json.loads(row[0]) for row in db.execute(
                    "SELECT document FROM cv_submissions WHERE cycle_id=? ORDER BY rowid",
                    (cycle_id,),
                )
            ]
            result_id = cycle.get("current_validation_result_id")
            result = None
            if result_id is not None:
                row = db.execute(
                    "SELECT document FROM cv_results WHERE cycle_id=? AND result_id=?",
                    (cycle_id, result_id),
                ).fetchone()
                if row is None:
                    return None
                result = json.loads(row[0])
                if result.get("validation_submission_id") not in {
                    submission["validation_submission_id"] for submission in submissions
                }:
                    return None
            _audit_runner_operation(
                db, "qa_runner_result_retrieved" if result is not None
                else "qa_runner_cycle_status_read", account_id, actor_id,
            )
            # The runner needs correlation and validation evidence, not
            # unrelated account, roster, financial or cycle history data.
            return {"cycle": cycle, "submissions": submissions, "current_result": result}

    def sync_submission_origins(self, graph) -> None:
        """Rebuild submission attribution from authoritative, committed SQLite facts."""
        from urllib.parse import quote

        from rdflib import Namespace, URIRef
        from app.core.namespaces import UAD

        prov = Namespace("http://www.w3.org/ns/prov#")
        prefix = "urn:uad:submission:"
        # The projection is read-only: do not initialize, migrate or update
        # the ledger, and do not access retained XML or a live GraphDB.
        uri = self.store.path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("BEGIN")
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_submissions'"
            ).fetchone()
            rows = db.execute(
                "SELECT submission_id, document FROM cv_submissions"
            ).fetchall() if exists else []

        desired = set()
        for submission_id, document in rows:
            record = json.loads(document)
            if "origin" not in record:
                # Historical submissions predate recorded attribution.
                # Do not invent their origin from today's environment or actor.
                continue
            origin = record["origin"]
            actor_id = record.get("actor_id")
            actor_type = record.get("actor_type")
            if actor_type == "human" and origin in _HUMAN_SUBMISSION_ORIGINS.values():
                actor_prefix = "urn:uad:user:"
            elif actor_type == "service" and origin in _SERVICE_SUBMISSION_ORIGINS.values():
                actor_prefix = "urn:uad:service:"
            else:
                raise ValueError("Invalid stored submission origin or actor type.")
            if (record.get("validation_submission_id") != submission_id
                    or not isinstance(actor_id, str) or not actor_id.strip()):
                raise ValueError("Invalid stored submission attribution.")
            node = URIRef(prefix + quote(submission_id, safe=""))
            actor = URIRef(actor_prefix + quote(actor_id, safe=""))
            desired.update({
                (node, RDF.type, UAD.ValidationSubmission),
                (node, UAD.submissionOrigin, UAD[origin]),
                (node, prov.wasAttributedTo, actor),
            })

        # Reconcile only the attribution triples owned by this projection.
        # Retain other RDF about the same subject and all unrelated graphs.
        current = {
            triple for triple in graph
            if isinstance(triple[0], URIRef) and triple[0].startswith(prefix)
            and (
                triple[1] in (UAD.submissionOrigin, prov.wasAttributedTo)
                or (triple[1] == RDF.type and triple[2] == UAD.ValidationSubmission)
            )
        }
        for triple in current - desired:
            graph.remove(triple)
        for triple in desired - current:
            graph.add(triple)

    def run(self, run_id):
        with self.store.connection() as db:
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='cv_results'"
            ).fetchone():
                return None
            row = db.execute(
                "SELECT r.document,c.customer_account_id "
                "FROM cv_results r JOIN account_validation_cycles c "
                "ON c.validation_cycle_id=r.cycle_id WHERE r.run_id=?",
                (run_id,),
            ).fetchone()
            return (
                (json.loads(row[0])["validation_run"], row[1])
                if row
                else None
            )


class Repository:
    """Transaction-bound adapters for lifecycle and credit services."""

    def __init__(self, db, cycle_id, *, submission_attribution=None):
        self.db, self.cycle_id = db, cycle_id
        self.submission_attribution = submission_attribution

    def get_by_id(self, cycle_id):
        row = self.db.execute(
            "SELECT document FROM cv_cycles WHERE cycle_id=?",
            (cycle_id,),
        ).fetchone()
        if not row:
            return None
        value = json.loads(row[0])
        value["created_at"] = datetime.fromisoformat(value["created_at"])
        return lifecycle.PendingValidationCycle(**value)

    def save(self, cycle):
        previous = self.get_by_id(cycle.validation_cycle_id)
        self.db.execute(
            "INSERT INTO account_validation_cycles VALUES(?,?,?) "
            "ON CONFLICT(validation_cycle_id) DO UPDATE SET state=excluded.state",
            (
                cycle.validation_cycle_id,
                cycle.customer_account_id,
                cycle.state,
            ),
        )
        self.db.execute(
            "INSERT INTO cv_cycles VALUES(?,?) "
            "ON CONFLICT(cycle_id) DO UPDATE SET document=excluded.document",
            (cycle.validation_cycle_id, encoded(cycle)),
        )
        if previous is None or previous.state != cycle.state:
            self.event(
                "history",
                {
                    "previous_state": previous.state if previous else None,
                    "current_state": cycle.state,
                    "effective_at": now().isoformat(),
                },
            )

    def event(self, kind, value):
        self.db.execute(
            "INSERT INTO cv_events(cycle_id,kind,document) VALUES(?,?,?)",
            (self.cycle_id, kind, encoded(value)),
        )

    def retain(self, artifact, integrity_digest):
        self.artifact = artifact
        return "sqlite:cv_submissions/" + self.submission_id

    def save_submission(self, submission):
        if self.submission_attribution is None:
            raise ValueError("Accepted submissions require authenticated attribution.")
        self.db.execute(
            "INSERT INTO cv_submissions VALUES(?,?,?,?)",
            (
                submission.validation_submission_id,
                self.cycle_id,
                encoded(
                    {
                        **asdict(submission),
                        "package_name": self.artifact.package_name,
                        **self.submission_attribution,
                    }
                ),
                self.artifact.content,
            ),
        )

    def submission_belongs_to_cycle(self, cycle_id, submission_id):
        return self.db.execute(
            "SELECT 1 FROM cv_submissions "
            "WHERE submission_id=? AND cycle_id=?",
            (submission_id, cycle_id),
        ).fetchone() is not None

    def get_active_for_cycle(self, cycle_id):
        for row in self.db.execute(
            "SELECT document FROM cv_attempts WHERE cycle_id=?",
            (cycle_id,),
        ):
            document = json.loads(row[0])
            if document["state"] == "running":
                return document
        return None

    def save_attempt(self, attempt):
        self.db.execute(
            "INSERT INTO cv_attempts VALUES(?,?,?)",
            (
                attempt.validation_attempt_id,
                self.cycle_id,
                encoded(attempt),
            ),
        )

    def save_result(self, result):
        self.result = result

    def append_result_history(self, cycle_id, result_id):
        self.event("history", {"result_id": result_id, "effective_at": now().isoformat()})

    def notify_validation_passed(self, cycle_id, result_id, message):
        self.event("notification", {"result_id": result_id, "message": message})

    def publish(self, event):
        self.event("credit", asdict(event))

    def append_history_event(self, cycle_id, event):
        self.event("history", asdict(event))


class CreditRepository:
    def __init__(self, db, *, roster_membership_id=None, validation_cycle_id=None):
        self.db = db
        self.validation_cycle_id = validation_cycle_id
        self.roster_membership_id = roster_membership_id

    def save(self, lot):
        self.db.execute(
            "UPDATE cv_credit_lots SET remaining=? WHERE lot_id=?",
            (lot.remaining_quantity, lot.validation_credit_lot_id),
        )

    def record(self, **event):
        if self.validation_cycle_id is not None and event.get("event_type") == "validation_credit_consumed":
            event["validation_cycle_id"] = self.validation_cycle_id
        if self.roster_membership_id is not None:
            event["roster_membership_id"] = self.roster_membership_id
        self.db.execute(
            "INSERT INTO cv_credit_history(document) VALUES(?)",
            (encoded({**event, "effective_at": now().isoformat()}),),
        )


def _coverage_for_recorded_result(run, selected_coverage):
    """Check actual execution and describe only the coverage performed."""
    schema = run.schema_assessment
    coverage = run.coverage
    selected_set = selected_coverage["constraint_sets"][0]
    selected_ids = selected_set["evaluated_rule_ids"]

    if (
        schema is None
        or not schema.well_formed
        or coverage is None
        or schema.sha256 != selected_coverage["schema"]["sha256"]
        or schema.schema_version != selected_coverage["schema"]["version"]
        or coverage.constraint_set.sha256 != selected_set["source_sha256"]
        or sorted(set(coverage.selected_rule_ids)) != selected_ids
    ):
        raise RuntimeError(
            "Recorded assessment does not match the governed schema "
            "and selected constraint source."
        )

    if schema.schema_valid is False:
        # A completed schema rejection is an actionable report outcome.
        # It is not an unavailable validator or incomplete data evaluation.
        if (
            run.processing_status != "failed"
            or run.data_validation_stage != "NOT_RUN_SCHEMA_GATE"
            or run.passed is not False
            or not schema.findings
            or run.findings
            or coverage.evaluated_rule_ids
            or coverage.complete
            or sorted(item.rule_id for item in coverage.not_evaluated)
            != sorted(coverage.selected_rule_ids)
            or any(not item.reason.strip() for item in coverage.not_evaluated)
        ):
            raise RuntimeError(
                "Schema rejection must retain its findings and identify "
                "all selected data constraints as not evaluated."
            )

        actual = deepcopy(selected_coverage)
        for constraint_set in actual["constraint_sets"]:
            constraint_set["selected_rule_ids"] = list(
                constraint_set["evaluated_rule_ids"]
            )
            constraint_set["evaluated_rule_ids"] = []
        actual["evaluation_scope"].update(
            {
                "xml_check": "Governed XSD assessment",
                "business_rules": (
                    "Not evaluated: the submitted XML failed the governed schema"
                ),
                "data_validation_stage": "NOT_RUN_SCHEMA_GATE",
            }
        )
        return actual

    # Preserve the existing full-coverage requirement for data-validation
    # results. Operational failures must not become actionable results.
    if (
        schema.schema_valid is not True
        or run.processing_status != "completed"
        or run.failure is not None
        or not coverage.complete
        or coverage.not_evaluated
        or sorted(coverage.evaluated_rule_ids) != selected_ids
    ):
        raise RuntimeError(
            "Recorded coverage does not match actual completed validation."
        )
    return selected_coverage


class UndeliveredValidation(RuntimeError):
    """An operational failure whose credit disposition has committed."""


def _finish_validation(db, account_id, request_key, cycle_id, actor_id):
    """Finish only an explicitly recorded outcome, under the caller's write lock."""
    pending = db.execute(
        "SELECT attempt_id, document FROM cv_pending_outcomes WHERE account_id=? AND request_key=?",
        (account_id, request_key),
    ).fetchone()
    if pending is None:
        return
    attempt_id, payload = pending
    outcome = json.loads(payload)
    if outcome["actor_id"] != actor_id:
        raise PermissionError("Validation outcome belongs to another actor")
    repo = Repository(db, cycle_id)
    attempt = repo.get_active_for_cycle(cycle_id)
    if not attempt or attempt["validation_attempt_id"] != attempt_id:
        raise ValueError("Pending outcome does not match the active attempt")
    submission_id = outcome["submission_id"]
    resume_id = outcome["resume_id"]
    roster_membership_id = outcome["roster_membership_id"]
    correction = outcome["correction"]
    if "run" in outcome:
        run = ValidationRun.model_validate(outcome["run"])
        actual_coverage = outcome["coverage"]
        result = lifecycle.produce_actionable_validation_result(
            submission_id,
            SimpleNamespace(
                ingestible=True,
                findings=(
                    tuple(run.findings)
                    + tuple(run.schema_assessment.findings)
                ),
            ),
            lambda: str(uuid4()),
            now,
            repo,
        )
        document = {
            **asdict(result),
            "validation_cycle_id": cycle_id,
            "validation_attempt_id": attempt_id,
            "validation_run_id": run.run_id,
            **({"pending_submission_id": resume_id} if resume_id is not None else {}),
            # Preserve the exact relationship for this result, even after the roster changes.
            **({"roster_membership_id": roster_membership_id}
               if roster_membership_id is not None else {}),
            "validation_run": run.model_dump(mode="json", by_alias=True),
            "findings": [
                finding.model_dump(mode="json")
                for finding in result.findings
            ],
            **actual_coverage,
        }
        db.execute(
            "INSERT INTO cv_results VALUES(?,?,?,?)",
            (
                result.validation_result_id,
                cycle_id,
                run.run_id,
                encoded(document),
            ),
        )
        if resume_id is not None:
            pending_submissions.change_status(
                db, resume_id, account_id, actor_id, "resuming", "resumed",
            )
        if correction:
            lifecycle.apply_corrected_actionable_validation_result(
                cycle_id, result, repo, repo
            )
        else:
            lifecycle.apply_first_actionable_validation_result(
                cycle_id, result, now, repo, repo
            )
        db.execute(
            "UPDATE cv_attempts SET document=? WHERE attempt_id=?",
            (
                encoded({**attempt, "state": "completed"}),
                attempt_id,
            ),
        )
    else:
        lot_id = outcome["lot_id"]
        failure_reason = outcome["failure_reason"]
        _fail_attempt(db, attempt, failure_reason, cancel_cycle=not correction)
        if lot_id is not None:
            db.execute(
                "UPDATE cv_credit_lots SET remaining=remaining+1 WHERE lot_id=?",
                (lot_id,),
            )
            # Preserve the original grant for audit when restoring its credit.
            db.execute(
                """UPDATE cv_validation_entitlements SET reversed_at=?
                   WHERE initial_cycle_id=? AND account_id=? AND reversed_at IS NULL""",
                (now().isoformat(), cycle_id, account_id),
            )
            CreditRepository(db, roster_membership_id=roster_membership_id).record(
                event_type="validation_credit_restored",
                validation_cycle_id=cycle_id,
                customer_account_id=account_id,
                validation_credit_lot_id=lot_id,
                actor_id=actor_id,
                quantity=1,
            )
        if resume_id is not None:
            pending_submissions.change_status(
                db, resume_id, account_id, actor_id, "resuming", "pending",
            )
    db.execute("DELETE FROM cv_pending_outcomes WHERE attempt_id=?", (attempt_id,))


def _fail_attempt(db, attempt, reason, *, cancel_cycle):
    """Close the execution without deciding whether any credit is refundable."""
    if cancel_cycle:
        cycle_id = attempt["validation_cycle_id"]
        repo = Repository(db, cycle_id)
        lifecycle.cancel_pending_cycle_for_validation_service_failure(
            cycle_id, attempt["validation_submission_id"],
            "Production validation could not complete; no actionable result was issued.",
            now, repo, repo,
        )
    db.execute(
        "UPDATE cv_attempts SET document=? WHERE attempt_id=?",
        (encoded({**attempt, "state": "failed", "failure_reason": reason}),
         attempt["validation_attempt_id"]),
    )


def list_unresolved_attempts(*, store, account_id, started_before, operator_id, authorize):
    """List overdue running attempts for review. Age alone never establishes abandonment."""
    if (not isinstance(operator_id, str) or not operator_id.strip()
            or not isinstance(account_id, str) or not account_id.strip()
            or not callable(authorize) or authorize(operator_id, account_id) is not True):
        raise PermissionError("Validation attempt review is not authorized")
    if not isinstance(started_before, datetime) or started_before.utcoffset() is None:
        raise ValueError("Review cutoff must be a timezone-aware datetime")

    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("""
            SELECT a.attempt_id, a.cycle_id, json_extract(a.document, '$.started_at') AS started_at
            FROM cv_attempts a
            JOIN account_validation_cycles c ON c.validation_cycle_id=a.cycle_id
            WHERE c.customer_account_id=? AND json_extract(a.document, '$.state')='running'
            ORDER BY started_at, a.attempt_id
        """, (account_id,))
        return [
            {"attempt_id": attempt_id, "cycle_id": cycle_id, "started_at": started_at,
             "status": "unresolved"}
            for attempt_id, cycle_id, started_at in rows
            if datetime.fromisoformat(started_at) < started_before
        ]


def _audit_scheduled_recovery(db, account_id):
    """Audit the service separately from the original customer's credit history."""
    db.execute(
        """INSERT INTO entry_audit (event_type, customer_account_id, actor_id)
           VALUES ('validation_attempt_recovered', ?, 'service:scheduled_recovery')""",
        (account_id,),
    )


def recover_abandoned_attempt(*, store, account_id, attempt_id, confirm_abandoned):
    """Resolve a stopped worker, restoring a credit only for a paid initial attempt."""
    # Worker liveness checks must not hold SQLite's write lock.
    if not callable(confirm_abandoned) or confirm_abandoned(attempt_id) is not True:
        return "unresolved"

    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        # A completed initial validation makes later attempts covered, including
        # corrections on the same cycle and new cycles after a passing result.
        covered = db.execute("""
            SELECT a.document, c.state
            FROM cv_attempts a
            JOIN account_validation_cycles c ON c.validation_cycle_id=a.cycle_id
            JOIN cv_entitled_cycles x ON x.cycle_id=a.cycle_id
            JOIN cv_validation_entitlements e ON e.entitlement_id=x.entitlement_id
            WHERE a.attempt_id=? AND c.customer_account_id=? AND e.account_id=?
              AND e.reversed_at IS NULL AND e.policy_id='IT-87'
              AND json_extract(a.document, '$.state')='running'
              AND EXISTS (SELECT 1 FROM cv_results WHERE cycle_id=e.initial_cycle_id)
              AND NOT EXISTS (SELECT 1 FROM cv_results r WHERE r.cycle_id=a.cycle_id
                              AND json_extract(r.document, '$.validation_attempt_id')=a.attempt_id)
              AND NOT EXISTS (SELECT 1 FROM cv_pending_outcomes WHERE attempt_id=a.attempt_id)
        """, (attempt_id, account_id, account_id)).fetchone()
        if covered:
            attempt = json.loads(covered[0])
            _fail_attempt(db, attempt, "Validation worker stopped before producing a result.",
                          cancel_cycle=covered[1] == "pending")
            _audit_scheduled_recovery(db, account_id)
            return "failed"

        row = db.execute("""
            SELECT a.cycle_id, a.document, r.request_key, r.request_digest, e.credit_lot_id
            FROM cv_attempts a
            JOIN cv_requests r ON r.cycle_id=a.cycle_id
            JOIN cv_validation_entitlements e
              ON e.initial_cycle_id=a.cycle_id AND e.account_id=r.account_id
            JOIN cv_credit_lots l ON l.lot_id=e.credit_lot_id AND l.account_id=e.account_id
            WHERE a.attempt_id=? AND r.account_id=? AND e.reversed_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM cv_results WHERE cycle_id=a.cycle_id)
              AND NOT EXISTS (SELECT 1 FROM cv_pending_outcomes WHERE attempt_id=a.attempt_id)
        """, (attempt_id, account_id)).fetchone()
        if row is None:
            return "unchanged"
        cycle_id, document, request_key, digest, lot_id = row
        attempt = json.loads(document)
        if attempt["state"] != "running":
            return "unchanged"

        # The original debit, not the recovery worker, supplies the attribution.
        history = db.execute("""
            SELECT document FROM cv_credit_history
            WHERE json_extract(document, '$.customer_account_id')=?
              AND json_extract(document, '$.validation_cycle_id')=?
              AND json_extract(document, '$.event_type') IN
                  ('validation_credit_consumed', 'validation_credit_restored')
        """, (account_id, cycle_id)).fetchall()
        if len(history) != 1:
            return "unresolved"
        debit = json.loads(history[0][0])
        if (debit["event_type"] != "validation_credit_consumed"
                or debit["validation_credit_lot_id"] != lot_id or debit["quantity"] != 1):
            return "unresolved"
        actor_id = debit["actor_id"]
        resume_id = None
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='cv_pending_submissions'").fetchone():
            for (candidate,) in db.execute("""
                SELECT pending_submission_id FROM cv_pending_submissions
                WHERE customer_account_id=? AND actor_id=? AND status='resuming'
            """, (account_id, actor_id)):
                if sha256(encoded(["resume", account_id, actor_id, candidate]).encode()).hexdigest() == digest:
                    resume_id = candidate
                    break

        outcome = dict(actor_id=actor_id, submission_id=attempt["validation_submission_id"],
                       resume_id=resume_id, roster_membership_id=debit.get("roster_membership_id"),
                       correction=False, lot_id=lot_id,
                       failure_reason="Validation worker stopped before producing a result.")
        db.execute("INSERT INTO cv_pending_outcomes(account_id,request_key,attempt_id,document) VALUES (?,?,?,?)",
                   (account_id, request_key, attempt_id, encoded(outcome)))
        _finish_validation(db, account_id, request_key, cycle_id, actor_id)
        _audit_scheduled_recovery(db, account_id)
        return "restored"


def submit_new_cycle(
    *, account_id, actor_id, package_name, content, request_key, entitlement_id=None,
    clarifies_request_key=None, roster_membership_id=None, target_cycle_id=None,
    pending_policy=None, pending_key=None, resume_id=None, reauthorize=None,
    service_identity=None,
):
    """Commit acceptance, execute validation, and retain its actual outcome."""
    attribution = _submission_attribution(actor_id, service_identity)
    qa_runner = service_identity == "UAD_DEPLOYMENT_TEST_RUNNER"
    if qa_runner and any(value is not None for value in (
        entitlement_id, clarifies_request_key, roster_membership_id, resume_id,
    )):
        raise RunnerScopeDenied("The QA runner cannot select another billing or retention context.")
    store = CycleStore()
    store.initialize()
    if resume_id is not None:
        if any(v is not None for v in (package_name, content, entitlement_id,
                                       clarifies_request_key, roster_membership_id)):
            raise ValueError("Resumption cannot substitute report details.")
        package_name = f"pending-{resume_id}.xml"
        request_digest = sha256(encoded(["resume", account_id, actor_id, resume_id]).encode()).hexdigest()
    else:
        request_digest = sha256(
            package_name.encode() + b"\0" + content
        ).hexdigest()
    if target_cycle_id is not None:
        if any(v is not None for v in (resume_id, entitlement_id, roster_membership_id, clarifies_request_key)):
            raise ValueError("Cannot override the target cycle's billing context.")
        request_digest = sha256(encoded(["resubmit", target_cycle_id, request_digest]).encode()).hexdigest()
    if entitlement_id is not None:
        request_digest = sha256(encoded([entitlement_id, request_digest]).encode()).hexdigest()
    if clarifies_request_key is not None:
        if not entitlement_id or not clarifies_request_key.strip():
            raise ValueError("Address clarification requires an entitlement and a rejected request.")
        request_digest = sha256(encoded([request_digest, clarifies_request_key]).encode()).hexdigest()
    if roster_membership_id is not None:
        request_digest = sha256(encoded(["roster", roster_membership_id, request_digest]).encode()).hexdigest()
    cycle_id = str(uuid4())
    correction = None

    with store.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if resume_id is not None or reauthorize is not None:
            reauthorize(db)
        runner_target = None
        if target_cycle_id is not None:
            if qa_runner:
                runner_target = _runner_owned_cycle(db, target_cycle_id, account_id, actor_id)
                if runner_target is None:
                    raise RunnerScopeDenied("The QA runner does not own the requested validation cycle.")
            # Bind the allowance and original sponsor under the same lock as acceptance.
            target = db.execute(
                """SELECT c.entitlement_id, r.document, a.state AS target_state
                   FROM cv_entitled_cycles c
                   JOIN account_validation_cycles a ON a.validation_cycle_id=c.cycle_id
                   JOIN cv_results r ON r.cycle_id=c.cycle_id
                   WHERE c.cycle_id=? AND a.customer_account_id=?
                   ORDER BY r.rowid LIMIT 1""", (target_cycle_id, account_id),
            ).fetchone()
            if not target:
                raise ValueError("No matching validation cycle for this account.")
            entitlement_id = target["entitlement_id"]
            roster_membership_id = json.loads(target["document"]).get("roster_membership_id")
        # Serialize acceptance with termination, including a change after the HTTP check.
        if roster_membership_id is not None and not store.store.active_membership_for_validation(
            db, roster_membership_id, account_id
        ):
            raise ValueError("An active roster membership is required.")
        existing = db.execute(
            "SELECT request_digest,cycle_id FROM cv_requests "
            "WHERE account_id=? AND request_key=?",
            (account_id, request_key),
        ).fetchone()
        if existing:
            if qa_runner and not _runner_owned_cycle(db, existing[1], account_id, actor_id):
                raise RunnerScopeDenied("The QA runner does not own the accepted request.")
            if existing[0] != request_digest:
                raise ValueError(
                    "Idempotency key already identifies different report content."
                )
            _finish_validation(db, account_id, request_key, existing[1], actor_id)
            return existing[1]

        # Never turn a retry of a retained request into a paid execution.
        retained = pending_submissions.existing_pending(
            db, account_id, actor_id, request_key, request_digest, now()
        )
        if retained is not None:
            return retained

        conflict = db.execute(
            "SELECT request_digest FROM cv_address_conflicts WHERE account_id=? AND request_key=?",
            (account_id, request_key),
        ).fetchone()
        if conflict:
            if conflict[0] != request_digest:
                raise ValueError("Request key already identifies a different address conflict.")
            raise AddressConflict("The subject address requires correction with a new request key.")

        if resume_id is not None:
            # IT-81R3S3. The request digest binds the operation, account,
            # authenticated actor and pending ID independently of the HTTP key.
            # BEGIN IMMEDIATE covers both this lookup and first acceptance.
            # A compensated attempt must not shadow a subsequent paid retry.
            accepted = db.execute(
                """SELECT DISTINCT r.cycle_id
                   FROM cv_requests AS r
                   JOIN cv_validation_entitlements AS e
                     ON e.account_id=r.account_id AND e.initial_cycle_id=r.cycle_id
                   JOIN cv_pending_submissions AS p
                     ON p.customer_account_id=r.account_id
                   WHERE r.account_id=? AND r.request_digest=?
                     AND p.pending_submission_id=? AND p.actor_id=?
                     AND p.status IN ('resuming', 'resumed')
                     AND e.reversed_at IS NULL
                   LIMIT 2""",
                (account_id, request_digest, resume_id, actor_id),
            ).fetchall()
            if len(accepted) > 1:
                raise ValueError("Ambiguous resumption history.")
            if accepted:
                # Reserve this additional key for the same operation. All key
                # conflict checks above still apply, including upload retries.
                accepted_id = accepted[0][0]
                db.execute(
                    """INSERT INTO cv_requests
                       (account_id, request_key, request_digest, cycle_id)
                       VALUES (?, ?, ?, ?)""",
                    (account_id, request_key, request_digest, accepted_id),
                )
                return accepted_id

            content = pending_submissions.claim_pending(
                db, submission_id=resume_id, account_id=account_id, actor_id=actor_id,
                policy=pending_policy, key=pending_key, now=now(),
            )
        if entitlement_id is not None:
            if clarifies_request_key is not None:
                pending = db.execute(
                    """SELECT json_extract(s.document, '$.report_id') AS report_id
                       FROM cv_address_conflicts f
                       JOIN cv_validation_entitlements e
                         ON e.entitlement_id=f.entitlement_id AND e.account_id=f.account_id
                       JOIN cv_submissions s ON s.cycle_id=e.initial_cycle_id
                       WHERE f.account_id=? AND f.entitlement_id=? AND f.request_key=?
                         AND f.resolved_submission_id IS NULL
                       ORDER BY s.rowid LIMIT 1""",
                    (account_id, entitlement_id, clarifies_request_key),
                ).fetchone()
                if not pending or not pending["report_id"]:
                    raise ValueError("No matching unresolved subject address conflict.")
            try:
                correction = _revision_cycle(db, account_id, entitlement_id, content)
            except AddressConflict:
                # No paid state has been created. Retain only the rejected request identity.
                db.execute(
                    """INSERT INTO cv_address_conflicts
                       (account_id, request_key, request_digest, entitlement_id, rejected_at)
                       VALUES (?, ?, ?, ?, ?)""",
                    (account_id, request_key, request_digest, entitlement_id, now().isoformat()),
                )
                db.commit()
                raise
            if target_cycle_id is not None:
                # A targeted runner revision may create an IT-87 successor
                # after a passing cycle closes, but it must not redirect an
                # open correction to another cycle. Human correction behavior
                # remains unchanged. _revision_cycle has already checked the
                # original allowance, subject address and active attempts.
                if correction:
                    if correction.validation_cycle_id != target_cycle_id:
                        raise ValueError("The specified cycle must be open for correction.")
                elif not (qa_runner and target["target_state"] == "passed-and-closed"):
                    raise ValueError("The specified cycle must be open for correction.")
            if correction:
                cycle_id = correction.validation_cycle_id
        else:
            # IT-85R5S1: the cycle and IT-87 allowance stay with the appraiser.
            # Resolve the payer under the same write lock as the membership check.
            payer_id = account_id
            if roster_membership_id is not None:
                membership = db.execute(
                    """SELECT client_account_id FROM roster_memberships
                       WHERE roster_membership_id=? AND appraiser_account_id=?
                         AND status='active' AND effective_to IS NULL""",
                    (roster_membership_id, account_id),
                ).fetchone()
                if membership is None:
                    raise ValueError("An active roster membership is required.")
                payer_id = membership["client_account_id"]
            lot_row = _select_credit_lot(db, payer_id)
            if not lot_row:
                if resume_id is not None:
                    raise PermissionError("A validation credit is required. The report remains pending until expiry.")
                if roster_membership_id is not None:
                    raise PermissionError(
                        "The ordering client must add validation credits. "
                        "Validation did not start. Your report was not saved for resumption. "
                        "Ask the client to purchase credits, then submit the report again "
                        "once the credits are available."
                    )
                if pending_policy is not None:
                    retained = pending_submissions.retain_pending(
                        db, account_id=account_id, actor_id=actor_id,
                        request_key=request_key, digest=request_digest, content=content,
                        policy=pending_policy, key=pending_key, now=now(),
                        check_report=lambda data: _subject_hash(data, ADDRESS_VERSION),
                    )
                    if retained is not None:
                        return retained
                raise PermissionError(
                    "Your account has no available validation credits. "
                    "Validation did not start. Your report was not saved for resumption. "
                    "Ask your billing administrator to purchase credits, then submit "
                    "the report again once the credits are available."
                )

            subject_hash = _subject_hash(content, ADDRESS_VERSION)

        repo = Repository(db, cycle_id, submission_attribution=attribution)
        # A clarification can start a successor after a pass. Keep the original
        # appraisal identity even if the corrected upload was renamed.
        report_id = correction.report_id if correction else package_name
        if runner_target is not None and correction is None:
            # Keep the closed appraisal's identity even when the runner
            # submits the next covered revision under a new filename.
            report_id = json.loads(runner_target["document"])["report_id"]
        if clarifies_request_key is not None:
            if correction and correction.report_id != pending["report_id"]:
                raise ValueError("Address clarification cannot change appraisal identity.")
            report_id = pending["report_id"]
        artifact = SimpleNamespace(
            report_id=report_id,
            package_name=package_name,
            content=content,
        )
        if correction:
            accept = lifecycle.accept_corrected_report_submission
        else:
            lifecycle.create_pending_validation_cycle(
                account_id, actor_id, artifact, lambda: cycle_id, now, repo
            )
            if entitlement_id is not None:
                db.execute("INSERT INTO cv_successor_cycles VALUES (?, ?)",
                           (cycle_id, entitlement_id))
            accept = lifecycle.accept_report_submission
        repo.submission_id = str(uuid4())
        submission = accept(
            cycle_id,
            artifact,
            lambda: repo.submission_id,
            now,
            repo,
            repo,
        )
        attempt = lifecycle.start_validation_attempt(
            cycle_id,
            submission.validation_submission_id,
            lambda: str(uuid4()),
            now,
            lambda attempt: None,
            repo,
        )
        if entitlement_id is None:
            credit_lot = ValidationCreditLot(*lot_row[:4])
            credits = CreditRepository(
                db, roster_membership_id=roster_membership_id, validation_cycle_id=cycle_id,
            )
            # The account-scoped retry check above runs under the same write lock.
            # Commit the original grant, debit and request identity together.
            db.execute(
                """INSERT INTO cv_validation_entitlements
                   (entitlement_id, account_id, initial_cycle_id, credit_lot_id,
                    policy_id, initial_validation_limit, resubmission_limit, authorized_at,
                    address_normalization_version, subject_address_hash)
                   VALUES (?, ?, ?, ?, 'IT-87', 1, 10, ?, ?, ?)""",
                (str(uuid4()), account_id, cycle_id, credit_lot.validation_credit_lot_id,
                 now().isoformat(), ADDRESS_VERSION, subject_hash),
            )
            consume_validation_credit(credit_lot, actor_id, credits, credits)
        if clarifies_request_key is not None:
            # The write lock covers the pending check, independent address match and audit.
            db.execute(
                """UPDATE cv_address_conflicts SET resolved_submission_id=?
                   WHERE account_id=? AND entitlement_id=? AND request_key=?""",
                (submission.validation_submission_id, account_id, entitlement_id, clarifies_request_key),
            )
            repo.event("address_clarification", {
                "entitlement_id": entitlement_id,
                "actor_id": actor_id,
                "clarifies_request_key": clarifies_request_key,
                "submission_id": submission.validation_submission_id,
                "effective_at": now().isoformat(),
            })
        db.execute(
            "INSERT INTO cv_requests VALUES(?,?,?,?)",
            (account_id, request_key, request_digest, cycle_id),
        )
        if qa_runner:
            # New acceptance and its audit commit together; a retry of an
            # existing request does not create a duplicate acceptance event.
            _audit_runner_operation(db, "qa_runner_submission_accepted", account_id, actor_id)

    # Acceptance and the running attempt are durable before execution starts.
    failure_reason = "Validation coverage could not be loaded."
    try:
        with _ENGINE_LOCK:
            load_required_rules.cache_clear()
            selected_coverage = current_coverage()
            failure_reason = "The submitted XML could not be decoded."
            xml_text = content.decode("utf-8" if resume_id is not None else "utf-8-sig")
            failure_reason = "The validation engine did not return a result."
            run = validation_service.validate(
                ValidationRequest(
                    package_name=package_name,
                    xml_text=xml_text,
                )
            )
            failure_reason = "The validation result could not be verified against the submission and coverage."
            if current_coverage() != selected_coverage:
                raise RuntimeError(
                    "Governed coverage changed during validation; "
                    "no passing result may be certified."
                )

        if (
            run.package_name != package_name
            or run.source_sha256
            != sha256(xml_text.encode("utf-8")).hexdigest()
        ):
            raise RuntimeError(
                "The validation result does not identify the submitted content."
            )

        # Malformed input and unavailable assessments retain the existing
        # execution-failure path. A well-formed schema rejection is handled
        # separately by the actual-coverage check.
        if (
            run.schema_assessment is None
            or not run.schema_assessment.well_formed
        ):
            failure_reason = "The report could not produce a complete actionable result."
            raise ValueError(failure_reason)

        failure_reason = "The validation result did not satisfy the required coverage."
        actual_coverage = _coverage_for_recorded_result(
            run, selected_coverage
        )

    except Exception as error:
        execution_error = error
        outcome = {"failure_reason": failure_reason}
    else:
        execution_error = None
        outcome = {"run": run.model_dump(mode="json", by_alias=True), "coverage": actual_coverage}

    # Persist the worker decision separately from applying it. A failed terminal
    # transaction leaves replayable evidence, never a second debit or engine run.
    outcome.update(actor_id=actor_id, submission_id=submission.validation_submission_id,
                   correction=bool(correction), resume_id=resume_id,
                   roster_membership_id=roster_membership_id,
                   lot_id=credit_lot.validation_credit_lot_id if entitlement_id is None else None)
    with store.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO cv_pending_outcomes(account_id,request_key,attempt_id,document) VALUES (?,?,?,?)",
            (account_id, request_key, attempt.validation_attempt_id, encoded(outcome)),
        )
    with store.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _finish_validation(db, account_id, request_key, cycle_id, actor_id)

    if execution_error is not None:
        error = execution_error
        # Only report compensation after its transaction has committed.
        disposition = (
            "The execution credit was restored."
            if entitlement_id is None else
            "No additional credit was charged. Your remaining allowance is unchanged."
        )
        message = f"{failure_reason} {disposition}"
        if isinstance(error, ValueError):
            raise ValueError(message) from error
        raise UndeliveredValidation(message) from error

    return cycle_id
