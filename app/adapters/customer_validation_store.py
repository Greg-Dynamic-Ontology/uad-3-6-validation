"""Durable customer-entry records and account-scoped cycle inventory.

Cycle lifecycle operations remain owned by validation_cycles. This adapter
provides account-entry persistence; it does not manufacture validation results.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4
import os
import sqlite3


def customer_store_path() -> Path:
    configured = os.environ.get("UAD_CUSTOMER_STORE")
    if configured:
        return Path(configured).expanduser().resolve()
    return Path(__file__).resolve().parents[2] / "data" / "customer-validation.sqlite3"


class CustomerValidationStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = (path or customer_store_path()).resolve()

    @contextmanager
    def connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS entry_users (
                    user_account_id TEXT PRIMARY KEY,
                    workos_user_id TEXT NOT NULL UNIQUE,
                    display_name TEXT NOT NULL,
                    internal_phone_number TEXT NOT NULL,
                    phone_verified INTEGER NOT NULL CHECK (phone_verified IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS entry_accounts (
                    customer_account_id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK (active IN (0, 1))
                );
                CREATE TABLE IF NOT EXISTS pending_appraiser_checks (
                    customer_account_id TEXT PRIMARY KEY REFERENCES entry_accounts(customer_account_id),
                    user_account_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    license_number TEXT NOT NULL,
                    issuing_state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS appraiser_verifications (
                    customer_account_id TEXT PRIMARY KEY REFERENCES entry_accounts(customer_account_id),
                    license_number TEXT NOT NULL,
                    issuing_state TEXT NOT NULL,
                    verification_date TEXT NOT NULL,
                    record_reference TEXT NOT NULL,
                    UNIQUE (issuing_state, license_number)
                );
                CREATE TABLE IF NOT EXISTS roster_memberships (
                    roster_membership_id TEXT PRIMARY KEY NOT NULL,
                    client_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    appraiser_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    license_number TEXT NOT NULL CHECK(length(trim(license_number)) > 0),
                    issuing_state TEXT NOT NULL CHECK(length(issuing_state) = 2),
                    status TEXT NOT NULL CHECK(status IN ('active', 'ended')),
                    effective_from TEXT NOT NULL,
                    effective_to TEXT,
                    CHECK(client_account_id <> appraiser_account_id),
                    CHECK((status = 'active' AND effective_to IS NULL) OR
                          (status = 'ended' AND effective_to IS NOT NULL AND effective_to >= effective_from))
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_roster_pair
                    ON roster_memberships(client_account_id, appraiser_account_id)
                    WHERE status = 'active';
                CREATE TABLE IF NOT EXISTS persona_assignments (
                    user_account_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    persona_code TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK (active IN (0, 1)),
                    PRIMARY KEY (user_account_id, persona_code, scope)
                );
                CREATE TABLE IF NOT EXISTS persona_assignment_audit (
                    event_id INTEGER PRIMARY KEY,
                    actor_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    effective_at TEXT NOT NULL,
                    action TEXT NOT NULL,
                    user_account_id TEXT NOT NULL,
                    persona_code TEXT NOT NULL,
                    scope TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS persona_rdf_outbox (
                    event_id INTEGER PRIMARY KEY REFERENCES persona_assignment_audit(event_id),
                    user_account_id TEXT NOT NULL,
                    persona_code TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending'
                );
                CREATE TABLE IF NOT EXISTS account_invoices (
                    invoice_id TEXT PRIMARY KEY NOT NULL,
                    customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    amount_cents INTEGER NOT NULL,
                    currency TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account_permission_grants (
                    user_account_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    permission TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK (active IN (0, 1)),
                    PRIMARY KEY (user_account_id, customer_account_id, permission)
                );
                CREATE TABLE IF NOT EXISTS entry_memberships (
                    customer_account_id TEXT NOT NULL REFERENCES entry_accounts,
                    user_account_id TEXT NOT NULL REFERENCES entry_users,
                    role TEXT NOT NULL,
                    active INTEGER NOT NULL CHECK (active IN (0, 1)),
                    PRIMARY KEY (customer_account_id, user_account_id, role)
                );
                CREATE TABLE IF NOT EXISTS account_validation_cycles (
                    validation_cycle_id TEXT PRIMARY KEY,
                    customer_account_id TEXT NOT NULL REFERENCES entry_accounts,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS account_member_invitations (
                    invitation_id TEXT PRIMARY KEY,
                    customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
                    recipient_email TEXT NOT NULL COLLATE NOCASE,
                    invited_by TEXT NOT NULL REFERENCES entry_users(user_account_id),
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS pending_member_recipient
                    ON account_member_invitations(customer_account_id, recipient_email)
                    WHERE status='pending';
                CREATE TABLE IF NOT EXISTS entry_audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    customer_account_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    effective_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            """)
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def assign_persona(self, *, actor_id: str, user_account_id: str,
                       persona_code: str, scope: str) -> None:
        self._set_persona_active(actor_id, user_account_id, persona_code, scope, active=True)

    def revoke_persona(self, *, actor_id: str, user_account_id: str,
                       persona_code: str, scope: str) -> None:
        self._set_persona_active(actor_id, user_account_id, persona_code, scope, active=False)

    def _set_persona_active(self, actor_id: str, user_account_id: str,
                            persona_code: str, scope: str, *, active: bool) -> None:
        """Commit the scoped change, its audit event and RDF work together."""
        from app.services.customer_accounts import list_human_personas

        environment = os.getenv("UAD_DEPLOYMENT_ENVIRONMENT", "local").strip().lower()
        if actor_id == user_account_id or environment not in {
            "local", "development", "test", "staging", "production"
        }:
            raise PermissionError("Permission denied.")
        if persona_code not in list_human_personas():
            raise ValueError("Unknown human persona.")

        with self.connection() as db:
            # Keep authorization valid through the write, even during concurrent revocation.
            db.execute("BEGIN IMMEDIATE")
            authorized = db.execute(
                """SELECT 1 FROM persona_assignments p
                   JOIN account_permission_grants g ON g.user_account_id=p.user_account_id
                       AND g.customer_account_id=p.scope
                   JOIN entry_accounts a ON a.customer_account_id=p.scope
                   WHERE p.user_account_id=? AND p.scope=? AND p.persona_code='access_administrator'
                       AND g.permission=? AND p.active=1 AND g.active=1 AND a.active=1""",
                (actor_id, scope, f"{environment}:manage_access"),
            ).fetchone()
            if authorized is None:
                raise PermissionError("Permission denied.")

            assignment = (user_account_id, persona_code, scope)
            if active:
                changed = db.execute(
                    """INSERT INTO persona_assignments (user_account_id, persona_code, scope, active)
                       VALUES (?, ?, ?, 1)
                       ON CONFLICT(user_account_id, persona_code, scope)
                       DO UPDATE SET active=1 WHERE active=0""", assignment,
                )
            else:
                changed = db.execute(
                    """UPDATE persona_assignments SET active=0
                       WHERE user_account_id=? AND persona_code=? AND scope=? AND active=1""",
                    assignment,
                )
            if not changed.rowcount:
                return
            event = db.execute(
                """INSERT INTO persona_assignment_audit
                   (actor_id, effective_at, action, user_account_id, persona_code, scope)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (actor_id, datetime.now(timezone.utc).isoformat(),
                 "assign" if active else "revoke", *assignment),
            )
            db.execute(
                """INSERT INTO persona_rdf_outbox (event_id, user_account_id, persona_code, scope)
                   VALUES (?, ?, ?, ?)""", (event.lastrowid, *assignment),
            )

    def sync_persona_assignments(self, graph) -> None:
        """Reconcile assignment triples from one authoritative SQLite snapshot.

        A caller staging RDF in memory must persist it before acknowledging
        outbox events. Rebuilding here never changes grants or delivery status.
        """
        from urllib.parse import quote

        from rdflib import Namespace, RDF, URIRef

        persona = Namespace("urn:uad:persona:")
        prefix = "urn:uad:assignment:"
        with self.connection() as db:
            rows = db.execute(
                """SELECT user_account_id, persona_code, scope
                   FROM persona_assignments WHERE active=1"""
            ).fetchall()

        desired = set()
        for row in rows:
            # Encode each component separately so embedded colons cannot merge keys.
            user, code, scope = (quote(value, safe="") for value in row)
            node = URIRef(f"{prefix}{user}:{code}:{scope}")
            desired.update({
                (node, RDF.type, persona.ActiveAssignment),
                (node, persona.identity, URIRef(f"urn:uad:user:{user}")),
                (node, persona.persona, persona[code]),
                (node, persona.scope, URIRef(f"urn:uad:account:{scope}")),
            })

        # Only assignment subjects belong to this projection. Reconcile stale
        # triples even when the outbox is empty or a previous run was interrupted.
        current = {
            triple for triple in graph
            if isinstance(triple[0], URIRef) and triple[0].startswith(prefix)
        }
        for triple in current - desired:
            graph.remove(triple)
        for triple in desired - current:
            graph.add(triple)

    def list_persona_assignments(self, human_user_id: str) -> list[dict]:
        """Return explicit assignments, including inactive ones, without inferring roles."""
        with self.connection() as db:
            rows = db.execute(
                """SELECT persona_code, scope, active FROM persona_assignments
                   WHERE user_account_id = ? ORDER BY persona_code, scope""",
                (human_user_id,),
            )
            return [dict(row) for row in rows]

    def invite_account_member(self, *, identity_id: str, owner_email: str,
                              account_id: str, recipient_email: str) -> tuple[str, bool]:
        """Record a pending invitation without creating an identity or granting access."""
        from app.services.customer_accounts import _valid_contact_email

        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self._company_owner(db, identity_id, account_id)
            if not owner_email:
                raise PermissionError()
            if (not _valid_contact_email(recipient_email)
                    or recipient_email.casefold() == owner_email.strip().casefold()):
                raise ValueError("Provide a different person's email address.")
            prior = db.execute(
                """SELECT invitation_id FROM account_member_invitations
                   WHERE customer_account_id=? AND recipient_email=? AND status='pending'""",
                (account_id, recipient_email),
            ).fetchone()
            if prior:
                return prior["invitation_id"], False
            invitation_id = str(uuid4())
            now = datetime.now(timezone.utc).isoformat()
            db.execute(
                """INSERT INTO account_member_invitations
                   (invitation_id, customer_account_id, recipient_email, invited_by, status, created_at)
                   VALUES (?, ?, ?, ?, 'pending', ?)""",
                (invitation_id, account_id, recipient_email, actor, now),
            )
            db.execute(
                """INSERT INTO entry_audit(event_type, customer_account_id, actor_id, effective_at)
                   VALUES ('account_member_invited', ?, ?, ?)""", (account_id, actor, now),
            )
            return invitation_id, True

    @staticmethod
    def _company_owner(db, identity_id, client_id):
        owner = db.execute(
            """SELECT u.user_account_id FROM entry_users u
               JOIN entry_memberships m USING(user_account_id)
               JOIN entry_accounts a USING(customer_account_id)
               WHERE u.workos_user_id=? AND a.customer_account_id=?
                 AND a.active=1 AND m.active=1 AND m.role='owner'""",
            (identity_id, client_id),
        ).fetchone()
        if owner is None:
            raise PermissionError()
        CustomerValidationStore._require_company(db, client_id)
        return owner["user_account_id"]

    @staticmethod
    def _require_company(db, client_id):
        # Older stores may have initialized only one onboarding path.
        for table in ("customer_signup_accounts", "customer_invitation_activations",
                      "customer_signup_grants"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                          (table,)).fetchone() and db.execute(
                f"SELECT 1 FROM {table} WHERE customer_account_id=? AND account_type='company'",
                (client_id,),
            ).fetchone():
                return
        raise PermissionError()

    def client_reports(self, *, identity_id: str, client_account_id: str, may_list) -> list[dict]:
        """Read authorized report metadata from the same snapshot as current permissions."""
        with self.connection() as db:
            db.execute("BEGIN")
            roles = db.execute(
                """SELECT u.user_account_id, m.role
                   FROM entry_users u JOIN entry_memberships m USING(user_account_id)
                   JOIN entry_accounts a USING(customer_account_id)
                   WHERE u.workos_user_id=? AND a.customer_account_id=?
                     AND u.phone_verified=1 AND a.active=1 AND m.active=1""",
                (identity_id, client_account_id),
            )
            if not any(may_list(row["user_account_id"], row["role"]) for row in roles):
                raise PermissionError()
            self._require_company(db, client_account_id)
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_results'"
            ).fetchone():
                return []

            # Match the exact historical relationship on each result. Current
            # roster participation alone never shares another report.
            rows = db.execute(
                """SELECT r.run_id AS validation_run_id, m.roster_membership_id,
                          json_extract(r.document, '$.completed_at') AS completed_at
                   FROM cv_results r
                   JOIN account_validation_cycles c ON c.validation_cycle_id=r.cycle_id
                   JOIN roster_memberships m
                     ON m.roster_membership_id=json_extract(r.document, '$.roster_membership_id')
                    AND m.appraiser_account_id=c.customer_account_id
                   WHERE m.client_account_id=?
                   ORDER BY completed_at DESC, r.run_id""",
                (client_account_id,),
            )
            return [dict(row) for row in rows]

    def add_roster_member(self, *, identity_id: str, client_account_id: str,
                          license_number: str, issuing_state: str) -> tuple[str, bool]:
        """Link stable accounts and retain the verified license as historical evidence."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self._company_owner(db, identity_id, client_account_id)
            proof = db.execute(
                """SELECT v.customer_account_id, v.license_number, v.issuing_state
                   FROM appraiser_verifications v JOIN entry_accounts a USING(customer_account_id)
                   WHERE v.license_number=? AND v.issuing_state=? AND a.active=1
                     AND v.customer_account_id<>?""",
                (license_number, issuing_state, client_account_id),
            ).fetchone()
            if proof is None:
                raise LookupError()
            appraiser_id = proof["customer_account_id"]
            existing = db.execute(
                """SELECT roster_membership_id FROM roster_memberships
                   WHERE client_account_id=? AND appraiser_account_id=? AND status='active'""",
                (client_account_id, appraiser_id),
            ).fetchone()
            if existing:
                return existing["roster_membership_id"], False

            membership_id = str(uuid4())
            started = datetime.now(timezone.utc).isoformat()
            db.execute(
                """INSERT INTO roster_memberships
                   (roster_membership_id, client_account_id, appraiser_account_id,
                    license_number, issuing_state, status, effective_from)
                   VALUES (?, ?, ?, ?, ?, 'active', ?)""",
                (membership_id, client_account_id, appraiser_id,
                 proof["license_number"], proof["issuing_state"], started),
            )
            db.execute(
                """INSERT INTO entry_audit(event_type, customer_account_id, actor_id, effective_at)
                   VALUES ('roster_member_added', ?, ?, ?)""",
                (client_account_id, actor, started),
            )
            return membership_id, True

    def end_roster_membership(self, *, identity_id: str, client_account_id: str,
                              membership_id: str) -> None:
        """End only this client's link. Preserve the original row and all report references."""
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = self._company_owner(db, identity_id, client_account_id)
            row = db.execute(
                """SELECT status, effective_from FROM roster_memberships
                   WHERE roster_membership_id=? AND client_account_id=?""",
                (membership_id, client_account_id),
            ).fetchone()
            if row is None:
                raise LookupError()
            if row["status"] == "ended":
                return
            now = datetime.now(timezone.utc)
            if now < datetime.fromisoformat(row["effective_from"]):
                raise ValueError("Membership has not started.")
            ended = now.isoformat()
            db.execute(
                """UPDATE roster_memberships SET status='ended', effective_to=?
                   WHERE roster_membership_id=? AND client_account_id=? AND status='active'""",
                (ended, membership_id, client_account_id),
            )
            db.execute(
                """INSERT INTO entry_audit(event_type, customer_account_id, actor_id, effective_at)
                   VALUES ('roster_member_ended', ?, ?, ?)""",
                (client_account_id, actor, ended),
            )

    @staticmethod
    def active_membership_for_validation(db, membership_id: str, appraiser_id: str) -> bool:
        return db.execute(
            """SELECT 1 FROM roster_memberships r
               JOIN entry_accounts c ON c.customer_account_id=r.client_account_id
               JOIN entry_accounts a ON a.customer_account_id=r.appraiser_account_id
               WHERE r.roster_membership_id=? AND r.appraiser_account_id=?
                 AND r.status='active' AND r.effective_to IS NULL
                 AND c.active=1 AND a.active=1""",
            (membership_id, appraiser_id),
        ).fetchone() is not None

    def active_roster_for_viewer(self, *, identity_id: str, client_account_id: str) -> list[dict]:
        """Read one company roster as its owner or an explicitly authorized administrator."""
        with self.connection() as db:
            db.execute("BEGIN")
            delegated = db.execute(
                """SELECT 1 FROM entry_users u
                   JOIN account_permission_grants g USING(user_account_id)
                   JOIN entry_accounts a USING(customer_account_id)
                   JOIN persona_assignments p ON p.user_account_id=u.user_account_id
                       AND p.scope=a.customer_account_id
                   WHERE u.workos_user_id=? AND a.customer_account_id=? AND a.active=1
                     AND g.permission='manage_roster' AND g.active=1 AND p.active=1
                     AND p.persona_code IN ('amc_administrator', 'lender_administrator')""",
                (identity_id, client_account_id),
            ).fetchone()
            if delegated:
                self._require_company(db, client_account_id)
            else:
                self._company_owner(db, identity_id, client_account_id)
            rows = db.execute(
                """SELECT roster_membership_id, client_account_id, appraiser_account_id,
                          license_number, issuing_state, status, effective_from
                   FROM roster_memberships
                   WHERE client_account_id=? AND status='active'
                   ORDER BY effective_from, roster_membership_id""",
                (client_account_id,),
            )
            return [dict(row) for row in rows]

    def roster_for_client(self, client_account_id: str) -> list[dict]:
        """Internal read. Preserve the original license even after verification changes."""
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT * FROM roster_memberships WHERE client_account_id=?
                   ORDER BY effective_from, roster_membership_id""", (client_account_id,),
            )]

    def appraiser_verification_for_account(self, customer_account_id: str) -> dict | None:
        """Only successful checks have a row in appraiser_verifications."""
        with self.connection() as db:
            row = db.execute(
                """SELECT customer_account_id, license_number, issuing_state,
                          verification_date, record_reference, 'verified' AS status
                   FROM appraiser_verifications WHERE customer_account_id=?
                   UNION ALL
                   SELECT customer_account_id, license_number, issuing_state,
                          NULL, NULL, 'pending'
                   FROM pending_appraiser_checks WHERE customer_account_id=?""",
                (customer_account_id, customer_account_id),
            ).fetchone()
            return {**dict(row), "verified": row["status"] == "verified"} if row else None

    def user_for_identity(self, workos_user_id: str) -> dict | None:
        with self.connection() as connection:
            row = connection.execute(
                "SELECT * FROM entry_users WHERE workos_user_id = ?", (workos_user_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def accounts_for_user(self, user_account_id: str) -> list[dict]:
        with self.connection() as connection:
            rows = connection.execute("""
                SELECT a.customer_account_id, a.label, m.role
                FROM entry_accounts a JOIN entry_memberships m
                  ON a.customer_account_id = m.customer_account_id
                WHERE m.user_account_id = ? AND a.active = 1 AND m.active = 1
                ORDER BY a.label, a.customer_account_id, m.role
            """, (user_account_id,)).fetchall()
        accounts = {}
        for row in rows:
            account = accounts.setdefault(row["customer_account_id"], {
                "customer_account_id": row["customer_account_id"],
                "label": row["label"], "roles": [],
            })
            account["roles"].append(row["role"])
        return list(accounts.values())

    def cycles_for_account(self, customer_account_id: str) -> list[dict]:
        with self.connection() as connection:
            return [dict(row) for row in connection.execute(
                "SELECT validation_cycle_id, state FROM account_validation_cycles "
                "WHERE customer_account_id = ? ORDER BY validation_cycle_id",
                (customer_account_id,),
            ).fetchall()]
