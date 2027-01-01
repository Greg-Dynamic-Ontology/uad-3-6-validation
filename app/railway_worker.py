"""Independent Railway campaign worker. The application database is never mounted here."""
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import json
import math
import re
import sqlite3
from statistics import median
import time
from uuid import uuid4

import httpx


_IDENTITY = "UAD_DEPLOYMENT_TEST_RUNNER"
_APPROVED_QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
_ENDPOINT = _APPROVED_QA_ENDPOINT
_RECOVERY_CHECK_INTERVAL_SECONDS = 30.0
_CAMPAIGN_OWNERSHIP_SECONDS = 300.0


class _BlockedTarget(Exception):
    """The worker must not send a request to this destination."""


class _UnknownCampaign(ValueError):
    """No configured campaign matches the authorized identifier."""


class _CampaignControlConflict(ValueError):
    """The requested command is incompatible with the durable run state."""


def _checked_endpoint():
    # Require the exact approved URL before either authenticated request.
    if _ENDPOINT != _APPROVED_QA_ENDPOINT:
        raise _BlockedTarget("Destination is not the approved QA endpoint")
    return _APPROVED_QA_ENDPOINT


@dataclass(frozen=True)
class CampaignWorker:
    storage_path: Path
    _token: str = field(repr=False)
    _transport: httpx.BaseTransport | None = field(default=None, repr=False)
    # Optional trusted adapter; by default reconcile through the QA HTTP API.
    reconcile_request: Callable[..., dict | None] | None = field(default=None, repr=False)
    _instance_id: str = field(default_factory=lambda: uuid4().hex, init=False,
                              repr=False, compare=False)

    def start_run(self, *, run_id: str, manifest_path: Path, delay_seconds: float) -> None:
        """Persist pacing for an existing suite without generating or submitting XML."""
        if type(delay_seconds) not in (int, float):
            raise TypeError("Delay must be a number of seconds")
        try:
            delay = float(delay_seconds)
        except OverflowError as error:
            raise ValueError("Delay exceeds the supported range") from error
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("Delay must be finite and nonnegative")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("A run ID is required")

        path = Path(manifest_path).resolve(strict=True)
        manifest_bytes = path.read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        revision = manifest.get("revision") if isinstance(manifest, dict) else None
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("A suite revision is required")
        pilot = manifest.get("pilot")
        if "pilot" in manifest:
            if not isinstance(pilot, dict) or not all(
                    isinstance(pilot.get(key), str) and pilot[key].strip()
                    for key in ("build", "environment", "measurement_origin")):
                raise ValueError("Pilot build, environment and measurement origin are required")

        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_runs (
                    run_id TEXT PRIMARY KEY NOT NULL,
                    manifest_path TEXT NOT NULL,
                    revision TEXT NOT NULL,
                    delay_seconds REAL NOT NULL CHECK (delay_seconds >= 0)
                )
            """)
            db.execute(
                "INSERT INTO campaign_runs (run_id, manifest_path, revision, delay_seconds) "
                "VALUES (?, ?, ?, ?)",
                (run_id, str(path), revision, delay),
            )
            if pilot is not None:
                # Bind the declared target and exact manifest before any POST.
                db.execute("""
                    CREATE TABLE IF NOT EXISTS campaign_pilot_provenance (
                        run_id TEXT PRIMARY KEY NOT NULL,
                        build TEXT NOT NULL,
                        environment TEXT NOT NULL,
                        measurement_origin TEXT NOT NULL,
                        manifest_digest TEXT NOT NULL
                    )
                """)
                db.execute(
                    "INSERT INTO campaign_pilot_provenance "
                    "(run_id, build, environment, measurement_origin, manifest_digest) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (run_id, pilot["build"], pilot["environment"],
                     pilot["measurement_origin"], sha256(manifest_bytes).hexdigest()),
                )

    def run_configuration(self, run_id: str) -> dict | None:
        """Recover the operator's settings without advancing the run."""
        uri = self.storage_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT run_id, manifest_path, revision, delay_seconds FROM campaign_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _read_pilot_provenance(db, run_id):
        # Older runs have no declared provenance; do not label them retroactively.
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='campaign_pilot_provenance'"
        ).fetchone() is None:
            return None
        return db.execute(
            "SELECT build, environment, measurement_origin, manifest_digest "
            "FROM campaign_pilot_provenance WHERE run_id=?", (run_id,),
        ).fetchone()

    @staticmethod
    def _check_pilot_manifest(provenance, manifest_bytes):
        if (provenance is not None
                and provenance["manifest_digest"] != sha256(manifest_bytes).hexdigest()):
            raise ValueError("The pilot manifest no longer matches the declared target")

    def pilot_report(self, run_id: str) -> dict:
        """Report durable measurements against the approved original-source manifest.

        Every planned original needs its own recorded end-to-end measurement,
        even if another original has identical XML. Unreceived cases and legacy
        receipts without reliable timing evidence remain missing.
        """
        config = self.run_configuration(run_id)
        if config is None:
            raise ValueError("Unknown campaign run")
        manifest_bytes = Path(config["manifest_path"]).read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if manifest["revision"] != config["revision"]:
            raise ValueError("The suite revision no longer matches the run")
        planned = [case["case_id"] for case in manifest["cases"]]
        if (not planned
                or any(not isinstance(case_id, str) or not case_id.strip()
                       for case_id in planned)
                or len(set(planned)) != len(planned)):
            raise ValueError("The pilot must identify distinct planned originals")
        planned_ids = set(planned)

        uri = self.storage_path.resolve().as_uri() + "?mode=ro"
        measured = {}
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            provenance = self._read_pilot_provenance(db, run_id)
            self._check_pilot_manifest(provenance, manifest_bytes)
            columns = {column["name"] for column in db.execute(
                "PRAGMA table_info(campaign_receipts)"
            )}
            required = {"run_id", "case_id", "dispatched_at",
                        "received_at", "duration_seconds"}
            if required <= columns:
                for row in db.execute(
                    "SELECT case_id, dispatched_at, received_at, duration_seconds "
                    "FROM campaign_receipts WHERE run_id=?",
                    (run_id,),
                ):
                    if row["case_id"] not in planned_ids:
                        continue
                    sent = row["dispatched_at"]
                    received = row["received_at"]
                    duration = row["duration_seconds"]
                    if not all(type(value) in (int, float) and math.isfinite(value)
                               for value in (sent, received, duration)):
                        continue
                    if received < sent or duration < 0 or duration != received - sent:
                        continue
                    measured[row["case_id"]] = dict(row)

        missing = [case_id for case_id in planned if case_id not in measured]
        measurements = [measured[case_id] for case_id in planned if case_id in measured]
        durations = sorted(row["duration_seconds"] for row in measurements)
        count = len(durations)
        # Empirical nearest rank: ceil(0.95 * count), with one-based ranks.
        stats = {
            "count": count,
            "minimum_seconds": durations[0] if count else None,
            "maximum_seconds": durations[-1] if count else None,
            "mean_seconds": math.fsum(value / count for value in durations) if count else None,
            "median_seconds": median(durations) if count else None,
            "p95_seconds": durations[(95 * count + 99) // 100 - 1] if count else None,
        }
        report = {
            "status": "INCOMPLETE" if missing else "COMPLETE",
            "measurements": measurements,
            "missing_case_ids": missing,
            "statistics": stats,
        }
        if provenance is not None:
            report.update({
                key: provenance[key] for key in ("build", "environment", "measurement_origin")
            })
        return report

    def choose_campaign_interval(self, *, run_id: str, build: str, environment: str,
                                 file_count: int, delay_seconds: float) -> dict:
        """Save a decision based on one complete pilot for the declared hosted target."""
        if not all(isinstance(value, str) and value.strip() for value in (build, environment)):
            raise ValueError("Build and environment are required")
        if type(file_count) is not int or file_count < 1:
            raise ValueError("Campaign file count must be a positive integer")
        if type(delay_seconds) not in (int, float):
            raise TypeError("Chosen delay must be a number of seconds")
        try:
            delay = float(delay_seconds)
        except OverflowError as error:
            raise ValueError("Chosen delay exceeds the supported range") from error
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("Chosen delay must be finite and nonnegative")

        report = self.pilot_report(run_id)
        if (report.get("measurement_origin") != "RAILWAY_HOSTED"
                or report.get("build") != build or report.get("environment") != environment):
            raise ValueError("Pilot provenance does not match the hosted build and environment")
        stats = report["statistics"]
        if report["status"] != "COMPLETE" or stats["count"] != 24:
            raise ValueError("The 24-original hosted pilot must be complete before selection")
        try:
            estimate = file_count * stats["mean_seconds"] + (file_count - 1) * delay
        except OverflowError as error:
            raise ValueError("Campaign estimate exceeds the supported range") from error
        if not math.isfinite(estimate):
            raise ValueError("Campaign estimate exceeds the supported range")
        record = {
            "run_id": run_id,
            "build": build,
            "environment": environment,
            "measurement_origin": report["measurement_origin"],
            "statistics": stats,
            "file_count": file_count,
            "chosen_delay_seconds": delay,
            "estimated_campaign_seconds": estimate,
        }
        # Append decisions; never overwrite previous pilot timing or choices.
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_interval_decisions (
                    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    build TEXT NOT NULL,
                    environment TEXT NOT NULL,
                    record_json TEXT NOT NULL
                )
            """)
            db.execute(
                "INSERT INTO campaign_interval_decisions "
                "(run_id, build, environment, record_json) VALUES (?, ?, ?, ?)",
                (run_id, build, environment, json.dumps(record, allow_nan=False)),
            )
        return record

    def pilot_history(self, *, build: str, environment: str) -> list[dict]:
        """Read saved interval decisions for exactly this build and environment."""
        uri = self.storage_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='campaign_interval_decisions'"
            ).fetchone() is None:
                return []
            return [json.loads(row[0]) for row in db.execute(
                "SELECT record_json FROM campaign_interval_decisions "
                "WHERE build=? AND environment=? ORDER BY decision_id",
                (build, environment),
            )]

    @staticmethod
    def _progress_inputs(now, initial_duration_seconds):
        if type(initial_duration_seconds) not in (int, float):
            raise TypeError("Initial duration must be a number of seconds")
        if type(now) not in (int, float):
            raise TypeError("Current time must be a number of seconds")
        try:
            initial_duration = float(initial_duration_seconds)
            instant = float(now)
        except OverflowError as error:
            raise ValueError("Progress estimate inputs exceed the supported range") from error
        if not math.isfinite(initial_duration) or initial_duration < 0:
            raise ValueError("Initial duration must be finite and nonnegative")
        if not math.isfinite(instant):
            raise ValueError("Current time must be finite")

        return instant, initial_duration

    def _campaign_snapshot(self, run_id):
        """Read the configuration, durable cursor, receipts and gate consistently."""
        uri = self.storage_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            tables = {row["name"] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name IN ('campaign_runs', 'campaign_receipts', "
                "'campaign_outstanding', 'campaign_run_controls')"
            )}
            if "campaign_runs" not in tables:
                return None
            config = db.execute(
                "SELECT run_id, manifest_path, revision, delay_seconds "
                "FROM campaign_runs WHERE run_id=?", (run_id,),
            ).fetchone()
            if config is None:
                return None
            receipts = []
            last_receipt = None
            if "campaign_receipts" in tables:
                columns = {column["name"] for column in db.execute(
                    "PRAGMA table_info(campaign_receipts)"
                )}
                # An older receipt may have no recorded duration.
                duration = ("duration_seconds" if "duration_seconds" in columns
                            else "NULL AS duration_seconds")
                receipts = db.execute(
                    f"SELECT case_id, {duration} FROM campaign_receipts WHERE run_id=?",
                    (run_id,),
                ).fetchall()
                # Only the latest result is needed for the operator's view.
                last_receipt = db.execute(
                    "SELECT case_id, cycle_id, received_at, next_eligible_at, result_json "
                    "FROM campaign_receipts WHERE run_id=? "
                    "ORDER BY received_at DESC, rowid DESC LIMIT 1", (run_id,),
                ).fetchone()
            state = None
            if "campaign_outstanding" in tables:
                state = db.execute(
                    "SELECT case_id, status, received_at, cycle_id "
                    "FROM campaign_outstanding WHERE run_id=?",
                    (run_id,),
                ).fetchone()
            paused = False
            if "campaign_run_controls" in tables:
                control = db.execute(
                    "SELECT paused FROM campaign_run_controls WHERE run_id=?", (run_id,),
                ).fetchone()
                paused = control is not None and bool(control["paused"])
            terminating = self._termination_requested(db, run_id)
            return config, receipts, state, paused, last_receipt, terminating

    @staticmethod
    def _estimate_snapshot(config, receipts, state, instant, initial_duration):
        # Completion is durable and does not require reopening the manifest.
        if state is not None and state["status"] == "COMPLETED":
            return {
                "total_cases": len(receipts), "completed_cases": len(receipts),
                "remaining_cases": 0, "estimated_remaining_seconds": 0.0,
            }

        manifest = json.loads(Path(config["manifest_path"]).read_text(encoding="utf-8"))
        if manifest["revision"] != config["revision"]:
            raise ValueError("The suite revision no longer matches the run")
        ready = {case["case_id"] for case in manifest["cases"] if case["status"] == "READY"}
        measured_receipts = [receipt for receipt in receipts if receipt["case_id"] in ready]
        completed = len(measured_receipts)
        remaining = len(ready) - completed
        durations = [receipt["duration_seconds"] for receipt in measured_receipts
                     if type(receipt["duration_seconds"]) in (int, float)
                     and math.isfinite(receipt["duration_seconds"])
                     and receipt["duration_seconds"] >= 0]
        per_case = (math.fsum(duration / len(durations) for duration in durations)
                    if durations else initial_duration)

        estimated_remaining = 0.0
        if remaining:
            delay = config["delay_seconds"]
            # Future intervals occur only between the unfinished validations.
            estimated_remaining = remaining * per_case + (remaining - 1) * delay
            if (state is not None and state["status"] == "RECEIVED"
                    and state["received_at"] is not None):
                # There is also a preceding wait if a result was just received.
                estimated_remaining += min(delay, max(
                    0.0, state["received_at"] + delay - instant,
                ))
        return {
            "total_cases": len(ready), "completed_cases": completed,
            "remaining_cases": remaining,
            "estimated_remaining_seconds": estimated_remaining,
        }

    def estimate_progress(self, *, run_id: str, now: float,
                          initial_duration_seconds: float) -> dict:
        """Estimate uninterrupted remaining work from durable receipt timings.

        Count unreceived cases at the measured mean (or the initial estimate
        until a measurement exists). Deduct an elapsed post-receipt wait,
        never add a wait after the last case, and do not forecast downtime
        or an in-flight validation's unobserved residual duration.
        """
        instant, initial_duration = self._progress_inputs(now, initial_duration_seconds)
        snapshot = self._campaign_snapshot(run_id)
        if snapshot is None:
            raise ValueError("Unknown campaign run")
        config, receipts, state, _, _, _ = snapshot
        return self._estimate_snapshot(config, receipts, state, instant, initial_duration)

    def campaign_status(self, *, run_id: str, now: float,
                        initial_duration_seconds: float) -> dict:
        """Return a read-only, payload-free view for an authorized remote operator."""
        instant, initial_duration = self._progress_inputs(now, initial_duration_seconds)
        snapshot = self._campaign_snapshot(run_id)
        if snapshot is None:
            raise _UnknownCampaign("Unknown campaign run")
        config, receipts, state, paused, receipt, terminating = snapshot
        progress = self._estimate_snapshot(config, receipts, state, instant, initial_duration)
        raw_status = state["status"] if state is not None else "READY"
        if terminating:
            status = "TERMINATING" if self._termination_pending(state) else "TERMINATED"
        elif raw_status == "COMPLETED":
            status = "COMPLETED"
        elif raw_status in ("BLOCKED", "CREDIT_BLOCKED"):
            status = "BLOCKED"
        elif paused or raw_status in ("UNCERTAIN", "RECOVERY_PAUSED"):
            status = "PAUSED"
        else:
            status = "READY" if raw_status in ("DISPATCH_READY", "CREDIT_RETRY_READY") else raw_status

        last_result = None
        if receipt is not None:
            evidence = json.loads(receipt["result_json"])
            if not isinstance(evidence, dict):
                raise ValueError("Invalid stored receipt")
            result = evidence.get("validation_run", {})
            if not isinstance(result, dict):
                raise ValueError("Invalid stored validation result")
            outcome = evidence.get("outcome")
            last_result = {
                "case_id": receipt["case_id"],
                "submission_id": evidence.get("submission_id"),
                "validation_cycle_id": receipt["cycle_id"],
                "validation_run_id": result.get("run_id"),
                "received_at": receipt["received_at"],
                "next_eligible_at": receipt["next_eligible_at"],
                # A legacy receipt has no reviewed verdict. Do not invent PASS.
                "outcome": outcome if outcome in ("PASS", "FAIL") else None,
            }
            if type(result.get("passed")) is bool:
                last_result["validation_passed"] = result["passed"]

        completion = None
        if status == "COMPLETED" and last_result is not None:
            completion = last_result["received_at"]
        elif status not in ("PAUSED", "BLOCKED", "TERMINATING", "TERMINATED"):
            completion = instant + progress["estimated_remaining_seconds"]
        return {
            "run_id": run_id,
            "status": status,
            "paused": paused,
            "termination_requested": terminating,
            "current_case_id": state["case_id"] if state is not None else None,
            "delay_seconds": config["delay_seconds"],
            "last_result": last_result,
            **progress,
            "estimated_completion_at": completion,
        }

    @staticmethod
    def _ensure_run_controls(db):
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_run_controls (
                run_id TEXT PRIMARY KEY NOT NULL,
                paused INTEGER NOT NULL CHECK (paused IN (0, 1))
            )
        """)

    @staticmethod
    def _termination_requested(db, run_id):
        # Older worker volumes have no termination table. Read-only
        # monitoring must not create or alter schema.
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_terminations'"
        ).fetchone() is None:
            return False
        return db.execute(
            "SELECT 1 FROM campaign_terminations WHERE run_id=?", (run_id,),
        ).fetchone() is not None

    @staticmethod
    def _termination_pending(row):
        # A known or possibly accepted submission remains outstanding until
        # its authoritative result is recorded. Positively unsent or refused
        # claims are not outstanding validations and must never be rearmed.
        return row is not None and (
            row["status"] in ("WAITING", "UNCERTAIN", "RECOVERY_PAUSED")
            or (row["status"] == "BLOCKED" and row["cycle_id"] is not None)
        )

    @staticmethod
    def _record_control_audit(db, *, run_id, command, actor_id, occurred_at, outcome):
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_control_audit (
                audit_id INTEGER PRIMARY KEY,
                run_id TEXT NOT NULL,
                command TEXT NOT NULL,
                actor_id TEXT NOT NULL,
                occurred_at REAL NOT NULL,
                outcome TEXT NOT NULL
            )
        """)
        db.execute(
            "INSERT INTO campaign_control_audit "
            "(run_id, command, actor_id, occurred_at, outcome) VALUES (?, ?, ?, ?, ?)",
            (run_id, command, actor_id, occurred_at, outcome),
        )

    def _audit_denied_control(self, *, run_id: str, command: str,
                              actor_id: str, now: float) -> None:
        """Record an access denial without inspecting or changing the run.

        The requested ID need not identify an existing campaign. Only the
        authenticated identity (or the unauthenticated sentinel), command,
        target and time are recorded; never copy request bodies or credentials.
        """
        instant, _ = self._progress_inputs(now, 0.0)
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._record_control_audit(
                db, run_id=run_id, command=command, actor_id=actor_id,
                occurred_at=instant, outcome="DENIED",
            )

    def terminate_run(self, *, run_id: str, actor_id: str, now: float) -> None:
        """Durably close the dispatch gate and audit the trusted operator.

        Termination cannot be undone. Only reconciliation of an already
        accepted or potentially accepted submission may continue.
        """
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise ValueError("An authenticated operator is required")
        instant, _ = self._progress_inputs(now, 0.0)
        if self.run_configuration(run_id) is None:
            raise _UnknownCampaign("Unknown campaign run")
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            # Both the original claim and actual POST use this reservation,
            # so no new POST can start after the termination commits.
            db.execute("BEGIN IMMEDIATE")
            already_requested = self._termination_requested(db, run_id)
            if not already_requested and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_outstanding'"
            ).fetchone() is not None:
                state = db.execute(
                    "SELECT status FROM campaign_outstanding WHERE run_id=?", (run_id,),
                ).fetchone()
                if state is not None and state[0] == "COMPLETED":
                    raise _CampaignControlConflict("Campaign already completed")
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_terminations (
                    run_id TEXT PRIMARY KEY NOT NULL
                )
            """)
            db.execute(
                "INSERT INTO campaign_terminations (run_id) VALUES (?) "
                "ON CONFLICT(run_id) DO NOTHING", (run_id,),
            )
            # Audit and gate commit together, including repeated idempotent
            # termination requests. An audit failure rolls back the gate.
            self._record_control_audit(
                db, run_id=run_id, command="terminate", actor_id=actor_id,
                occurred_at=instant, outcome="ACCEPTED",
            )

    def _set_run_paused(self, run_id: str, paused: bool, *,
                        actor_id: str | None = None, now: float | None = None) -> None:
        """Change the dispatch gate without changing the receipt or its deadline."""
        # Trusted local worker operations retain their existing interface.
        # Remote commands must carry both the authenticated actor and time.
        instant = None
        if actor_id is not None or now is not None:
            if not isinstance(actor_id, str) or not actor_id.strip():
                raise ValueError("An authenticated operator is required")
            instant, _ = self._progress_inputs(now, 0.0)
        if self.run_configuration(run_id) is None:
            raise _UnknownCampaign("Unknown campaign run")
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if self._termination_requested(db, run_id):
                raise _CampaignControlConflict("A terminated campaign cannot pause or resume")
            self._ensure_run_controls(db)
            db.execute(
                "INSERT INTO campaign_run_controls (run_id, paused) "
                "VALUES (?, ?) ON CONFLICT(run_id) DO UPDATE SET paused=excluded.paused",
                (run_id, int(paused)),
            )
            if not paused and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_outstanding'"
            ).fetchone():
                # Only a definitively refused submission may be re-armed.
                # Generic blocks and ambiguous acknowledgements stay closed.
                db.execute(
                    "UPDATE campaign_outstanding SET status='CREDIT_RETRY_READY' "
                    "WHERE run_id=? AND status='CREDIT_BLOCKED' "
                    "AND cycle_id IS NULL AND received_at IS NULL AND result_json IS NULL "
                    "AND request_key IS NOT NULL",
                    (run_id,),
                )
            if instant is not None:
                # An accepted remote command and its audit record are a
                # single transaction, including any credit retry rearming.
                self._record_control_audit(
                    db, run_id=run_id, command="pause" if paused else "resume",
                    actor_id=actor_id, occurred_at=instant, outcome="ACCEPTED",
                )

    def pause_run(self, *, run_id: str, actor_id: str | None = None,
                  now: float | None = None) -> None:
        """Prevent the campaign from claiming another case."""
        self._set_run_paused(run_id, True, actor_id=actor_id, now=now)

    def resume_run(self, *, run_id: str, actor_id: str | None = None,
                   now: float | None = None) -> None:
        """Re-enable dispatch, including an explicitly resumed credit refusal."""
        self._set_run_paused(run_id, False, actor_id=actor_id, now=now)

    @staticmethod
    def _read_ownership(db, run_id):
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_ownership'"
        ).fetchone() is None:
            return None
        return db.execute(
            "SELECT token, worker_instance, expires_at FROM campaign_ownership WHERE run_id=?",
            (run_id,),
        ).fetchone()

    @staticmethod
    def _busy_state():
        return {
            "status": "BUSY", "case_id": None, "received_at": None,
            "next_eligible_at": None,
            "reason": "Exclusive campaign ownership is unavailable",
        }

    def _owns_campaign(self, db, run_id, token, now=None):
        lease = self._read_ownership(db, run_id)
        if lease is None:
            # Explicit single-step operation remains available for unmanaged runs.
            return token is None
        return (token is not None and lease["token"] == token
                and lease["worker_instance"] == self._instance_id
                and (now is None or lease["expires_at"] > now))

    def _acquire_campaign_ownership(self, run_id, token, read_clock):
        if self.run_configuration(run_id) is None:
            raise ValueError("Unknown campaign run")
        uri = self.storage_path.resolve().as_uri() + "?mode=ro"
        # Reject a live owner without acquiring a write lock or changing state.
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            lease = self._read_ownership(db, run_id)
            if lease is not None and lease["expires_at"] > read_clock():
                return False

        try:
            with closing(sqlite3.connect(self.storage_path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS campaign_ownership (
                        run_id TEXT PRIMARY KEY NOT NULL,
                        token TEXT NOT NULL,
                        worker_instance TEXT NOT NULL,
                        expires_at REAL NOT NULL
                    )
                """)
                now = read_clock()
                lease = self._read_ownership(db, run_id)
                if lease is not None and lease["expires_at"] > now:
                    return False
                db.execute(
                    "INSERT INTO campaign_ownership (run_id, token, worker_instance, expires_at) "
                    "VALUES (?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET "
                    "token=excluded.token, worker_instance=excluded.worker_instance, "
                    "expires_at=excluded.expires_at",
                    (run_id, token, self._instance_id, now + _CAMPAIGN_OWNERSHIP_SECONDS),
                )
                return True
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", 0) & 0xff in (
                    sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return False
            raise

    def _release_campaign_ownership(self, run_id, token, now):
        # Leave the ownership record: a managed run must not revert to
        # unowned single-step dispatch merely because its service stopped.
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.execute(
                "UPDATE campaign_ownership SET expires_at=? WHERE run_id=? AND token=?",
                (now, run_id, token),
            )

    def run_campaign(self, *, run_id: str, customer_account_id: str,
                     clock: Callable[[], float] = time.time,
                     sleep: Callable[[float], None] = time.sleep,
                     poll_interval_seconds: float = 1.0) -> dict:
        """Run a configured campaign in the independent service, not the workstation.

        The durable state machine owns dispatch, recovery, operator pause and
        closure. A permanent reconciliation pause requires intervention;
        transient outages and operator pauses leave the service waiting.
        """
        if type(poll_interval_seconds) not in (int, float):
            raise TypeError("Poll interval must be a number of seconds")
        try:
            interval = float(poll_interval_seconds)
        except OverflowError as error:
            raise ValueError("Poll interval exceeds the supported range") from error
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("Poll interval must be finite and positive")
        if not callable(clock) or not callable(sleep):
            raise TypeError("A clock and sleep function are required")

        def read_clock():
            value = clock()
            if type(value) not in (int, float):
                raise TypeError("Clock must return a numeric UTC instant")
            try:
                instant = float(value)
            except OverflowError as error:
                raise ValueError("Clock instant exceeds the supported range") from error
            if not math.isfinite(instant):
                raise ValueError("Clock must return a finite UTC instant")
            return instant

        token = uuid4().hex
        if not self._acquire_campaign_ownership(run_id, token, read_clock):
            return self._busy_state()

        last_due_receipt = None
        while True:
            state = self.advance_run(
                run_id=run_id, customer_account_id=customer_account_id,
                now=read_clock(), receipt_clock=read_clock, _ownership_token=token,
            )
            status = state["status"]
            if status == "BUSY":
                return state
            if (status in ("COMPLETED", "BLOCKED", "TERMINATED")
                    or state.get("target_check") == "BLOCKED"
                    or state.get("reconciliation_blocked")):
                self._release_campaign_ownership(run_id, token, read_clock())
                return state
            if status == "PAUSED":
                # The public state deliberately groups a manual pause,
                # retryable uncertainty, and a nonauthoritative recovery pause.
                # Only the last of these requires the service to return for
                # intervention; transient recovery remains durably throttled.
                uri = self.storage_path.resolve().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as db:
                    row = db.execute(
                        "SELECT status FROM campaign_outstanding WHERE run_id=?",
                        (run_id,),
                    ).fetchone()
                if row is not None and row[0] == "RECOVERY_PAUSED":
                    self._release_campaign_ownership(run_id, token, read_clock())
                    return state

            wait = interval
            if status == "RECEIVED" and state["next_eligible_at"] is not None:
                remaining = state["next_eligible_at"] - read_clock()
                if remaining > 0:
                    # Do not oversleep the pacing deadline with a polling tick.
                    wait = min(wait, remaining)
                else:
                    receipt = (state["case_id"], state["received_at"])
                    if receipt != last_due_receipt:
                        # Zero delay or an already elapsed wait: attempt the
                        # next dispatch now, without a gratuitous sleep.
                        last_due_receipt = receipt
                        continue
            # Positive sleeps prevent a busy loop while waiting for results,
            # intervention, or the next bounded recovery check.
            sleep(min(wait, _CAMPAIGN_OWNERSHIP_SECONDS / 3))

    def advance_run(self, *, run_id: str, customer_account_id: str, now: float,
                    receipt_clock: Callable[[], float] | None = None,
                    _ownership_token: str | None = None) -> dict:
        """Advance one case at a time, paced from its final-result receipt.

        Explicit simulated advances use now as the receipt instant. The
        autonomous service supplies a clock sampled after HTTP delivery.
        """
        config = self.run_configuration(run_id)
        if config is None:
            raise ValueError("Unknown campaign run")

        # Each managed execution has its own durable claim identity, even
        # when the same Python object starts a replacement loop.
        worker_instance = _ownership_token or self._instance_id

        def ownership_clock():
            return now if receipt_clock is None else receipt_clock()

        def network_allowed():
            uri = self.storage_path.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                db.row_factory = sqlite3.Row
                return self._owns_campaign(db, run_id, _ownership_token, ownership_clock())

        if not network_allowed():
            return self._busy_state()

        def read_state(db):
            return db.execute(
                "SELECT * FROM campaign_outstanding WHERE run_id=?", (run_id,)
            ).fetchone()

        def public_state(row, *, termination_requested=False):
            if row is None:
                return {
                    "status": "TERMINATED" if termination_requested else "READY",
                    "case_id": None, "received_at": None, "next_eligible_at": None,
                }
            state = {
                "status": (
                    "PAUSED" if row["status"] in ("UNCERTAIN", "RECOVERY_PAUSED")
                    else "BLOCKED" if row["status"] == "CREDIT_BLOCKED"
                    else row["status"]
                ),
                "case_id": row["case_id"],
                "received_at": row["received_at"],
                "next_eligible_at": (
                    row["received_at"] + config["delay_seconds"]
                    if row["received_at"] is not None else None
                ),
            }
            if row["cycle_id"] is not None:
                state["validation_cycle_id"] = row["cycle_id"]
            if row["result_json"] is not None:
                state.update(json.loads(row["result_json"]))
            if row["reason"] is not None:
                state["reason"] = row["reason"]
            if termination_requested:
                pending = self._termination_pending(row)
                state["status"] = "TERMINATING" if pending else "TERMINATED"
                if pending and row["status"] in ("RECOVERY_PAUSED", "BLOCKED"):
                    # Preserve uncertainty; intervention is necessary before
                    # evidence can be reconciled. Dispatch stays closed.
                    state["reconciliation_blocked"] = True
            return state

        def record_receipt(db, row):
            # Retain the completed case even when the outstanding cursor advances.
            delay = config["delay_seconds"]
            eligible = row["received_at"] + delay
            dispatched = row["dispatched_at"]
            # Legacy claims have no send timestamp. Do not invent a duration.
            duration = (
                row["received_at"] - dispatched
                if dispatched is not None and row["received_at"] >= dispatched
                else None
            )
            db.execute(
                "INSERT INTO campaign_receipts "
                "(run_id, case_id, package_name, cycle_id, received_at, "
                "next_eligible_at, result_json, dispatched_at, duration_seconds, delay_seconds) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, case_id) DO NOTHING",
                (run_id, row["case_id"], row["package_name"], row["cycle_id"],
                 row["received_at"], eligible, row["result_json"], dispatched,
                 duration, delay),
            )
            db.execute(
                "INSERT INTO checkpoints (campaign, case_key, received_at, next_eligible_at) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(campaign) DO UPDATE SET "
                "case_key=excluded.case_key, received_at=excluded.received_at, "
                "next_eligible_at=excluded.next_eligible_at",
                (run_id, row["case_id"], row["received_at"], eligible),
            )

        manifest_path = Path(config["manifest_path"])

        def remaining_ready_cases(db):
            manifest_bytes = manifest_path.read_bytes()
            self._check_pilot_manifest(self._read_pilot_provenance(db, run_id), manifest_bytes)
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            if manifest["revision"] != config["revision"]:
                raise ValueError("The suite revision no longer matches the run")
            completed = {item["case_id"] for item in db.execute(
                "SELECT case_id FROM campaign_receipts WHERE run_id=?", (run_id,)
            )}
            return [case for case in manifest["cases"]
                    if case["status"] == "READY" and case["case_id"] not in completed]

        def close_after_receipt(db, row):
            # The final claim records whether it exhausts the ready cases, so
            # normal closure needs no manifest read after the final submission.
            last = row["last_ready_case"]
            if last is None:
                # A legacy claim has no snapshot. Close only when the original
                # suite is available and the remaining ready cases are known.
                try:
                    last = not remaining_ready_cases(db)
                except (OSError, KeyError, TypeError, ValueError):
                    return row
            if last:
                db.execute(
                    "UPDATE campaign_outstanding SET status='COMPLETED' "
                    "WHERE run_id=? AND case_id=? AND status='RECEIVED'",
                    (run_id, row["case_id"]),
                )
                return read_state(db)
            return row

        xml_text = None
        with closing(sqlite3.connect(self.storage_path)) as db, db:
            db.row_factory = sqlite3.Row
            # Serialize lease renewal, the pause gate and the durable case claim.
            db.execute("BEGIN IMMEDIATE")
            current_time = ownership_clock()
            if not self._owns_campaign(db, run_id, _ownership_token, current_time):
                return self._busy_state()
            if _ownership_token is not None:
                db.execute(
                    "UPDATE campaign_ownership SET expires_at=max(expires_at, ?) "
                    "WHERE run_id=? AND token=?",
                    (current_time + _CAMPAIGN_OWNERSHIP_SECONDS, run_id, _ownership_token),
                )
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_outstanding (
                    run_id TEXT PRIMARY KEY NOT NULL,
                    case_id TEXT NOT NULL,
                    customer_account_id TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    cycle_id TEXT,
                    status TEXT NOT NULL,
                    received_at REAL,
                    result_json TEXT,
                    reason TEXT,
                    request_key TEXT,
                    worker_instance TEXT,
                    dispatched_at REAL,
                    expected_findings_json TEXT,
                    xml_digest TEXT,
                    next_recovery_check_at REAL,
                    last_ready_case INTEGER CHECK (last_ready_case IN (0, 1))
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS campaign_receipts (
                    run_id TEXT NOT NULL,
                    case_id TEXT NOT NULL,
                    package_name TEXT NOT NULL,
                    cycle_id TEXT NOT NULL,
                    received_at REAL NOT NULL,
                    next_eligible_at REAL NOT NULL,
                    result_json TEXT NOT NULL,
                    dispatched_at REAL,
                    duration_seconds REAL,
                    delay_seconds REAL,
                    PRIMARY KEY (run_id, case_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS checkpoints (
                    campaign TEXT PRIMARY KEY,
                    case_key TEXT NOT NULL,
                    received_at REAL NOT NULL,
                    next_eligible_at REAL NOT NULL
                )
            """)
            self._ensure_run_controls(db)
            # Upgrade existing worker storage without inventing keys for old submissions.
            columns = {column["name"] for column in db.execute(
                "PRAGMA table_info(campaign_outstanding)"
            )}
            if "request_key" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN request_key TEXT")
            if "worker_instance" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN worker_instance TEXT")
            if "dispatched_at" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN dispatched_at REAL")
            if "expected_findings_json" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN expected_findings_json TEXT")
            if "xml_digest" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN xml_digest TEXT")
            if "next_recovery_check_at" not in columns:
                db.execute("ALTER TABLE campaign_outstanding ADD COLUMN next_recovery_check_at REAL")
            if "last_ready_case" not in columns:
                db.execute(
                    "ALTER TABLE campaign_outstanding ADD COLUMN last_ready_case INTEGER "
                    "CHECK (last_ready_case IN (0, 1))"
                )

            # Add nullable fields to preserve pre-existing receipts as evidence,
            # without fabricating any missing historical measurement.
            receipt_columns = {column["name"] for column in db.execute(
                "PRAGMA table_info(campaign_receipts)"
            )}
            for column in ("dispatched_at", "duration_seconds", "delay_seconds"):
                if column not in receipt_columns:
                    db.execute(f"ALTER TABLE campaign_receipts ADD COLUMN {column} REAL")
            row = read_state(db)
            terminating = self._termination_requested(db, run_id)
            if row is not None and row["customer_account_id"] != customer_account_id:
                raise ValueError("The account does not match the outstanding case")
            # Upgrade an already-recorded legacy receipt without waiting
            # out its former final delay or manufacturing completion evidence.
            if (row is not None and row["status"] == "RECEIVED"
                    and row["last_ready_case"] is None):
                record_receipt(db, row)
                if not terminating:
                    row = close_after_receipt(db, row)
            if terminating and (
                    not self._termination_pending(row)
                    or row["status"] in ("RECOVERY_PAUSED", "BLOCKED")):
                return public_state(row, termination_requested=True)
            if row is not None and row["status"] == "COMPLETED":
                return public_state(row)

            control = db.execute(
                "SELECT paused FROM campaign_run_controls WHERE run_id=?", (run_id,)
            ).fetchone()
            if control is not None and control["paused"]:
                if row is None:
                    return {
                        "status": "PAUSED", "case_id": None,
                        "received_at": None, "next_eligible_at": None,
                    }
                if row["status"] in ("RECEIVED", "CREDIT_RETRY_READY", "DISPATCH_READY"):
                    return {**public_state(row), "status": "PAUSED"}
            if row is not None and row["status"] == "RECEIVED":
                if now < row["received_at"] + config["delay_seconds"]:
                    return public_state(row)
                # Also supports a receipt saved by the preceding R11S2 implementation.
                record_receipt(db, row)

            retry_claim = row is not None and row["status"] in (
                "CREDIT_RETRY_READY", "DISPATCH_READY",
            )
            if row is None or row["status"] == "RECEIVED" or retry_claim:
                try:
                    remaining = remaining_ready_cases(db)
                    case = remaining[0] if remaining else None
                    if case is None:
                        if retry_claim:
                            raise ValueError("The reserved case no longer belongs to the suite")
                        if row is not None:
                            return public_state(row)
                        raise ValueError("The suite has no ready case")
                    xml_path = (manifest_path.parent / case["xml_path"]).resolve(strict=True)
                    if not xml_path.is_relative_to(manifest_path.parent):
                        raise ValueError("The case XML must be within the suite")
                    xml = xml_path.read_bytes()
                    digest = sha256(xml).hexdigest()
                    if digest != case["xml_digest"]:
                        raise ValueError("The case XML digest no longer matches the manifest")
                    xml_text = xml.decode("utf-8")
                    # Snapshot the reviewed expectations with the claim so recovery
                    # cannot assess a receipt against a subsequently changed manifest.
                    expected_json = (
                        json.dumps(case["expected_findings"])
                        if "expected_findings" in case else None
                    )
                    if retry_claim and (
                        case["case_id"] != row["case_id"]
                        or xml_path.name != row["package_name"]
                        or digest != row["xml_digest"]
                        or expected_json != row["expected_findings_json"]
                        or int(len(remaining) == 1) != row["last_ready_case"]
                        or not row["request_key"]
                    ):
                        raise ValueError("The reserved case no longer matches its reviewed claim")
                except (OSError, KeyError, TypeError, ValueError):
                    if not retry_claim:
                        raise
                    db.execute(
                        "UPDATE campaign_outstanding SET status='BLOCKED', reason=? WHERE run_id=?",
                        ("Reviewed reserved case is unavailable or changed; verify the suite", run_id),
                    )
                    return public_state(read_state(db))

                if retry_claim:
                    # An explicitly refused or positively unsent POST can reuse
                    # its original identity and snapshot. Waiting for operator
                    # intervention is not part of validation timing.
                    db.execute(
                        "UPDATE campaign_outstanding SET status='WAITING', worker_instance=?, "
                        "dispatched_at=?, reason=NULL, next_recovery_check_at=NULL WHERE run_id=?",
                        (worker_instance, now, run_id),
                    )
                else:
                    # Commit the stable key and UTC send instant with the claim before POST.
                    db.execute(
                        "INSERT INTO campaign_outstanding "
                        "(run_id, case_id, customer_account_id, package_name, status, "
                        "request_key, worker_instance, dispatched_at, expected_findings_json, "
                        "last_ready_case, xml_digest) "
                        "VALUES (?, ?, ?, ?, 'WAITING', ?, ?, ?, ?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET "
                        "case_id=excluded.case_id, package_name=excluded.package_name, "
                        "status='WAITING', cycle_id=NULL, received_at=NULL, result_json=NULL, "
                        "reason=NULL, request_key=excluded.request_key, "
                        "worker_instance=excluded.worker_instance, dispatched_at=excluded.dispatched_at, "
                        "expected_findings_json=excluded.expected_findings_json, "
                        "next_recovery_check_at=NULL, last_ready_case=excluded.last_ready_case, "
                        "xml_digest=excluded.xml_digest",
                        (run_id, case["case_id"], customer_account_id, xml_path.name,
                         uuid4().hex, worker_instance, now, expected_json,
                         int(len(remaining) == 1), digest),
                    )
                row = read_state(db)

            # Reserve a read-only recovery attempt before leaving the claim
            # transaction. Persist the reservation across worker replacements
            # so repeated advances cannot flood an unavailable host.
            if (row["status"] in ("WAITING", "UNCERTAIN")
                    and (row["status"] == "UNCERTAIN"
                         or row["worker_instance"] != worker_instance)):
                deadline = row["next_recovery_check_at"]
                if deadline is not None and now < deadline:
                    return public_state(row, termination_requested=terminating)
                db.execute(
                    "UPDATE campaign_outstanding SET status='UNCERTAIN', "
                    "worker_instance=?, next_recovery_check_at=? WHERE run_id=?",
                    (worker_instance, now + _RECOVERY_CHECK_INTERVAL_SECONDS, run_id),
                )
                row = read_state(db)

        def update_state(sql, values):
            with closing(sqlite3.connect(self.storage_path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                # A late HTTP response cannot overwrite the replacement's state.
                if not self._owns_campaign(db, run_id, _ownership_token):
                    return self._busy_state()
                db.execute(sql, (*values, run_id, row["case_id"]))
                return public_state(
                    read_state(db), termination_requested=self._termination_requested(db, run_id),
                )

        def block(reason):
            return update_state(
                "UPDATE campaign_outstanding SET status='BLOCKED', reason=? "
                "WHERE worker_instance=? AND run_id=? AND case_id=? AND status='WAITING'",
                (reason, worker_instance),
            )

        def recovery_state(status, reason):
            return update_state(
                "UPDATE campaign_outstanding SET status=?, reason=? "
                "WHERE request_key IS ? AND worker_instance IS ? "
                "AND next_recovery_check_at IS ? "
                "AND run_id=? AND case_id=? AND status IN ('WAITING', 'UNCERTAIN')",
                (status, reason, row["request_key"], row["worker_instance"],
                 row["next_recovery_check_at"]),
            )

        if row["status"] not in ("WAITING", "UNCERTAIN"):
            return public_state(row, termination_requested=terminating)

        if row["status"] == "UNCERTAIN" or row["worker_instance"] != worker_instance:
            # A previous instance may have submitted successfully even if it never
            # recorded a cycle ID. Neither that case nor its successor may be sent.
            key = row["request_key"]
            if not key:
                return recovery_state("RECOVERY_PAUSED", "Outstanding case has no durable request key")
            try:
                if not network_allowed():
                    return self._busy_state()
                _checked_endpoint()
                reconcile = (
                    self._lookup_request_by_key
                    if self.reconcile_request is None else self.reconcile_request
                )
                receipt = reconcile(
                    customer_account_id=customer_account_id, request_key=key,
                )
                cycle_id = receipt["validation_cycle_id"]
                if (receipt["customer_account_id"] != customer_account_id
                        or receipt["request_key"] != key
                        or not isinstance(cycle_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]+", cycle_id)
                        or (row["cycle_id"] is not None and row["cycle_id"] != cycle_id)):
                    return recovery_state("RECOVERY_PAUSED", "Request reconciliation did not match")
            except httpx.HTTPStatusError as error:
                # Transient unavailability permits another bounded, read-only
                # lookup. Absence, denial and conflict still require intervention.
                code = error.response.status_code
                if code >= 500 or code in (408, 429):
                    return recovery_state(
                        "UNCERTAIN", "QA host unavailable; reconciliation will be retried",
                    )
                return recovery_state("RECOVERY_PAUSED", "Request reconciliation is uncertain")
            except httpx.TransportError:
                return recovery_state(
                    "UNCERTAIN", "QA host unreachable; reconciliation will be retried",
                )
            except Exception:
                # No authoritative match: do not retry the POST, poll an unverified
                # cycle, expose adapter failures, or advance the campaign.
                return recovery_state("RECOVERY_PAUSED", "Request reconciliation is uncertain")

            return update_state(
                "UPDATE campaign_outstanding SET status='WAITING', cycle_id=?, "
                "worker_instance=?, reason=NULL, next_recovery_check_at=NULL "
                "WHERE request_key=? AND worker_instance IS ? "
                "AND next_recovery_check_at IS ? "
                "AND run_id=? AND case_id=? AND status IN ('WAITING', 'UNCERTAIN')",
                (cycle_id, worker_instance, key, row["worker_instance"],
                 row["next_recovery_check_at"]),
            )

        try:
            if xml_text is not None:
                # The durable claim was committed before acquiring this lock.
                # Hold the worker-volume write reservation during the POST:
                # even an expiring lease cannot be replaced mid-submission.
                # No host database connection is involved.
                with closing(sqlite3.connect(self.storage_path)) as db, db:
                    db.row_factory = sqlite3.Row
                    db.execute("BEGIN IMMEDIATE")
                    if not self._owns_campaign(db, run_id, _ownership_token, ownership_clock()):
                        return self._busy_state()
                    current = read_state(db)
                    if (current is None or current["request_key"] != row["request_key"]
                            or current["worker_instance"] != worker_instance
                            or current["status"] != "WAITING"
                            or current["cycle_id"] is not None):
                        return self._busy_state()
                    # Termination can win in the gap between claim and POST.
                    # This claim is positively unsent, not a validation.
                    if self._termination_requested(db, run_id):
                        db.execute(
                            "UPDATE campaign_outstanding SET status='DISPATCH_READY', "
                            "dispatched_at=NULL WHERE run_id=? AND request_key=?",
                            (run_id, row["request_key"]),
                        )
                        return public_state(read_state(db), termination_requested=True)
                    # Remote pause can commit between the durable claim and
                    # this write reservation. No POST has been attempted in
                    # this branch; preserve the same key and reviewed content
                    # as safely unsent, and retry only when dispatch is allowed.
                    control = db.execute(
                        "SELECT paused FROM campaign_run_controls WHERE run_id=?", (run_id,),
                    ).fetchone()
                    if control is not None and control["paused"]:
                        db.execute(
                            "UPDATE campaign_outstanding SET status='DISPATCH_READY', "
                            "dispatched_at=NULL WHERE run_id=? AND request_key=?",
                            (run_id, row["request_key"]),
                        )
                        return {**public_state(read_state(db)), "status": "PAUSED"}
                    try:
                        receipt = self.submit(customer_account_id=customer_account_id,
                                              package_name=row["package_name"], xml_text=xml_text,
                                              request_key=row["request_key"])
                    except httpx.HTTPStatusError as error:
                        if error.response.status_code != 402:
                            raise
                        # Only the submission's authoritative credit refusal is
                        # retryable on explicit resume. Record it under the same
                        # claim lock, with no cycle, receipt, outcome or debit.
                        db.execute(
                            "UPDATE campaign_outstanding SET status='CREDIT_BLOCKED', reason=? "
                            "WHERE run_id=? AND request_key=?",
                            ("QA validation credit required; awaiting authorized replenishment",
                             run_id, row["request_key"]),
                        )
                        return public_state(read_state(db))
                cycle_id = receipt["validation_cycle_id"]
                if (receipt["customer_account_id"] != customer_account_id
                        or not isinstance(cycle_id, str)
                        or not re.fullmatch(r"[A-Za-z0-9_-]+", cycle_id)):
                    return recovery_state("UNCERTAIN", "Invalid QA account or cycle receipt")
                return update_state(
                    "UPDATE campaign_outstanding SET cycle_id=? "
                    "WHERE worker_instance=? AND run_id=? AND case_id=? "
                    "AND status='WAITING' AND cycle_id IS NULL",
                    (cycle_id, worker_instance),
                )

            cycle_id = row["cycle_id"]
            if cycle_id is None:
                # A submission is already claimed but its receipt is not yet recorded.
                return public_state(row, termination_requested=terminating)

            if not network_allowed():
                return self._busy_state()
            with self._qa_client() as client:
                response = client.get(f"{_checked_endpoint()}/{cycle_id}",
                                      params={"customer_account_id": customer_account_id})
                response.raise_for_status()
                if response.status_code != 200:
                    return public_state(row, termination_requested=terminating)
                received_at = now if receipt_clock is None else receipt_clock()
                try:
                    detail = response.json()
                    evidence = self._correlated_final_result(detail, cycle_id, row["package_name"])
                except (KeyError, TypeError, ValueError):
                    evidence = None

            if evidence is None:
                return public_state(row, termination_requested=terminating)

            # A completed validation can fail its reviewed constraint test.
            # Retain the discrepancy as evidence without blocking the next case.
            if row["expected_findings_json"] is not None:
                from app.services.gse_constraint_sources import assess_variant_outcome

                expected = json.loads(row["expected_findings_json"])
                run = evidence["validation_run"]
                report = dict(run)
                # Hosted validation uses passed; the assessor also accepts rejected.
                report["rejected"] = bool(run.get("rejected")) or run.get("passed") is False
                assessment = assess_variant_outcome(expected_findings=expected, report=report)
                evidence.update(
                    outcome=assessment["status"],
                    expected_findings=expected,
                    observed_findings=run.get("findings"),
                )
                if "reason" in assessment:
                    evidence["reason"] = assessment["reason"]

            # Record the correlated receipt and checkpoint atomically before
            # allowing any later advance to claim its successor.
            with closing(sqlite3.connect(self.storage_path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN IMMEDIATE")
                if not self._owns_campaign(db, run_id, _ownership_token):
                    return self._busy_state()
                changed = db.execute(
                    "UPDATE campaign_outstanding SET status='RECEIVED', received_at=?, result_json=? "
                    "WHERE run_id=? AND case_id=? AND cycle_id=? "
                    "AND worker_instance=? AND status='WAITING'",
                    (received_at, json.dumps(evidence), run_id, row["case_id"],
                     cycle_id, worker_instance),
                ).rowcount
                current = read_state(db)
                terminating = self._termination_requested(db, run_id)
                if changed:
                    record_receipt(db, current)
                    # Termination closes after the actual outstanding receipt
                    # without treating unsubmitted cases as completed.
                    if not terminating:
                        current = close_after_receipt(db, current)
                return public_state(current, termination_requested=terminating)
        except _BlockedTarget as error:
            return {**block(str(error)), "target_check": "BLOCKED"}
        except httpx.HTTPStatusError as error:
            if error.response.is_redirect:
                return {**block("QA worker refuses redirects"), "target_check": "BLOCKED"}
            code = error.response.status_code
            if code >= 500 or code in (408, 409):
                return recovery_state("UNCERTAIN", f"QA request returned HTTP {code}")
            return block(f"QA host returned HTTP {code}")
        except httpx.RequestError:
            return recovery_state("UNCERTAIN", "QA request failed; reconciliation required")
        except (KeyError, TypeError, ValueError):
            return recovery_state("UNCERTAIN", "Missing or malformed QA submission receipt")

    @staticmethod
    def _correlated_final_result(detail, cycle_id, package_name):
        """Return evidence only for the completed result of the submitted cycle and package."""
        cycle = detail["cycle"]
        result = detail["current_result"]
        if (cycle["validation_cycle_id"] != cycle_id
                or not cycle["current_validation_result_id"]
                or result is None
                or cycle["current_validation_result_id"] != result["validation_result_id"]):
            return None
        submission_id = result["validation_submission_id"]
        submissions = [item for item in detail["submissions"]
                       if item["validation_submission_id"] == submission_id]
        if not submission_id or len(submissions) != 1 or submissions[0]["package_name"] != package_name:
            return None
        run = result["validation_run"]
        if (run["package_name"] != package_name or not run["run_id"]
                or run["data_validation_stage"] != "COMPLETED"):
            return None
        return {"submission_id": submission_id, "validation_run": run}

    def checkpoint(self, campaign: str) -> dict | None:
        """Read the durable cursor without dispatching or advancing a case."""
        uri = self.storage_path.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            row = db.execute(
                "SELECT case_key, received_at, next_eligible_at FROM checkpoints WHERE campaign=?",
                (campaign,),
            ).fetchone()
        return dict(row) if row is not None else None

    def _qa_client(self):
        return httpx.Client(transport=self._transport, trust_env=False, follow_redirects=False,
                            timeout=90.0, headers={"Authorization": f"Bearer {self._token}"})

    def _lookup_request_by_key(self, *, customer_account_id: str, request_key: str) -> dict:
        """Recover an accepted cycle through the read-only, authenticated QA API."""
        # Worker-generated keys are URL-safe. Do not allow a stored key to
        # alter the approved route, query, or destination.
        if not isinstance(request_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", request_key):
            raise ValueError("Invalid durable request key")
        with self._qa_client() as client:
            response = client.get(
                f"{_checked_endpoint()}/by-request-key/{request_key}",
                params={"customer_account_id": customer_account_id},
            )
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("An authoritative request receipt is required")

            def unique_members(pairs):
                # Reject ambiguity before the JSON decoder collapses duplicate
                # names into just the last value.
                result = {}
                for name, value in pairs:
                    if name in result:
                        raise ValueError("Duplicate member in request receipt")
                    result[name] = value
                return result

            return response.json(object_pairs_hook=unique_members)

    def submit(self, *, customer_account_id: str, package_name: str, xml_text: str,
               request_key: str | None = None) -> dict:
        with self._qa_client() as client:
            response = client.post(
                _checked_endpoint(),
                params={"customer_account_id": customer_account_id},
                headers={"Idempotency-Key": request_key} if request_key is not None else None,
                json={"customer_account_id": customer_account_id,
                      "package_name": package_name, "xml_text": xml_text},
            )
            response.raise_for_status()
            return response.json()

    def run_hosted_case(self, *, case_id: str, customer_account_id: str,
                        package_name: str, xml_text: str) -> dict:
        """Submit once through the QA customer API and retrieve its saved result."""
        def blocked(reason):
            return {"case_id": case_id, "status": "BLOCKED", "reason": reason}

        try:
            receipt = self.submit(customer_account_id=customer_account_id,
                                  package_name=package_name, xml_text=xml_text)
            cycle_id = receipt["validation_cycle_id"]
            if (receipt["customer_account_id"] != customer_account_id
                    or not isinstance(cycle_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", cycle_id)):
                return blocked("Invalid QA account or cycle receipt")
            with self._qa_client() as client:
                response = client.get(f"{_checked_endpoint()}/{cycle_id}",
                                      params={"customer_account_id": customer_account_id})
                response.raise_for_status()
                detail = response.json()

            cycle = detail["cycle"]
            result = detail["current_result"]
            if (cycle["validation_cycle_id"] != cycle_id or not cycle["current_validation_result_id"]
                    or cycle["current_validation_result_id"] != result["validation_result_id"]):
                return blocked("QA cycle or result mismatch")
            submission_id = result["validation_submission_id"]
            submissions = [item for item in detail["submissions"]
                           if item["validation_submission_id"] == submission_id]
            if not submission_id or len(submissions) != 1 or submissions[0]["package_name"] != package_name:
                return blocked("QA submission mismatch")
            run = result["validation_run"]
            if run["package_name"] != package_name or not run["run_id"]:
                return blocked("QA validation run mismatch")
        except _BlockedTarget as error:
            return {**blocked(str(error)), "target_check": "BLOCKED"}
        except httpx.HTTPStatusError as error:
            if error.response.is_redirect:
                return {**blocked("QA worker refuses redirects"), "target_check": "BLOCKED"}
            if error.response.status_code == 402:
                return blocked("QA validation credit required")
            return blocked(f"QA host returned HTTP {error.response.status_code}")
        except httpx.RequestError:
            return blocked("QA request failed. Check submission history before retrying.")
        except (KeyError, TypeError, ValueError):
            return blocked("Missing or malformed QA result evidence")

        return {"case_id": case_id, "validation_cycle_id": cycle_id,
                "submission_id": submission_id, "validation_run": run}


def create_campaign_control_app(*, worker: CampaignWorker, authenticate, authorize,
                                clock: Callable[[], float] = time.time,
                                initial_duration_seconds: float):
    """Build the worker-owned HTTP boundary for remote campaign monitoring.

    Trusted server adapters authenticate the operator and check a current
    run-specific grant on every request. The client supplies neither worker
    credentials nor a database path. Constructing this app starts no campaign
    and performs no validation or network request.
    """
    from fastapi import FastAPI, HTTPException, Request
    from fastapi.responses import JSONResponse

    if not callable(authenticate) or not callable(authorize) or not callable(clock):
        raise TypeError("Trusted control authentication, authorization and clock are required")

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    headers = {"Cache-Control": "private, no-store", "Vary": "Cookie, Authorization"}

    def command_time():
        try:
            instant, _ = worker._progress_inputs(clock(), 0.0)
        except Exception:
            raise HTTPException(503, "Campaign control unavailable.", headers=headers) from None
        return instant

    def reject(run_id, command, actor, status_code, detail, *, now=None):
        # Denials have their own transaction and must never query the protected
        # run to determine the response. If auditing is unavailable, fail
        # closed instead of performing the command or claiming it was audited.
        instant = command_time() if now is None else now
        try:
            worker._audit_denied_control(
                run_id=run_id, command=command, actor_id=actor, now=instant,
            )
        except (sqlite3.Error, OSError, TypeError, ValueError):
            raise HTTPException(503, "Campaign control unavailable.", headers=headers) from None
        raise HTTPException(status_code, detail, headers=headers)

    def require_operator(request, run_id, command):
        try:
            actor = authenticate(request)
        except Exception:
            reject(run_id, command, "UNAUTHENTICATED", 503, "Campaign control unavailable.")
        if not isinstance(actor, str) or not actor.strip() or actor == "UNAUTHENTICATED":
            reject(run_id, command, "UNAUTHENTICATED", 401, "Authentication required.")
        try:
            granted = authorize(actor, run_id, "control_campaign")
        except Exception:
            reject(run_id, command, actor, 503, "Campaign control unavailable.")
        if granted is not True:
            reject(run_id, command, actor, 403, "Campaign access denied.")
        return actor

    def require_command_origin(request, run_id, command, actor):
        # Cookie-authenticated browser mutations must prove same origin.
        # Headerless, cookie-free clients still require trusted authentication.
        origins = request.headers.getlist("origin")
        sites = request.headers.getlist("sec-fetch-site")
        expected = str(request.base_url.replace(path="")).rstrip("/")
        if (len(origins) > 1 or len(sites) > 1
                or (sites and sites[0].lower() not in ("same-origin", "none"))
                or (origins and origins != [expected])
                or (not origins and (request.cookies or sites))):
            reject(run_id, command, actor, 403,
                   "Campaign commands require a same-origin request.")

    @app.get("/campaigns/{run_id}")
    def status(request: Request, run_id: str):
        actor = require_operator(request, run_id, "inspect")
        try:
            view = worker.campaign_status(
                run_id=run_id, now=clock(), initial_duration_seconds=initial_duration_seconds,
            )
        except _UnknownCampaign:
            reject(run_id, "inspect", actor, 404, "Campaign not found.")
        except (sqlite3.Error, OSError, KeyError, TypeError, ValueError):
            raise HTTPException(503, "Campaign status unavailable.", headers=headers) from None
        return JSONResponse(view, headers=headers)

    def change_pause(request, run_id, paused):
        command = "pause" if paused else "resume"
        actor = require_operator(request, run_id, command)
        require_command_origin(request, run_id, command, actor)
        instant = command_time()
        try:
            if paused:
                worker.pause_run(run_id=run_id, actor_id=actor, now=instant)
            else:
                worker.resume_run(run_id=run_id, actor_id=actor, now=instant)
        except _CampaignControlConflict:
            reject(run_id, command, actor, 409, "Campaign cannot pause or resume.", now=instant)
        except _UnknownCampaign:
            reject(run_id, command, actor, 404, "Campaign not found.", now=instant)
        except (sqlite3.Error, OSError, TypeError, ValueError):
            raise HTTPException(503, "Campaign control unavailable.", headers=headers) from None
        return JSONResponse({"run_id": run_id, "paused": paused}, headers=headers)

    @app.post("/campaigns/{run_id}/pause")
    def pause(request: Request, run_id: str):
        return change_pause(request, run_id, True)

    @app.post("/campaigns/{run_id}/resume")
    def resume(request: Request, run_id: str):
        return change_pause(request, run_id, False)

    @app.post("/campaigns/{run_id}/terminate")
    def terminate(request: Request, run_id: str):
        actor = require_operator(request, run_id, "terminate")
        require_command_origin(request, run_id, "terminate", actor)
        instant = command_time()
        try:
            worker.terminate_run(run_id=run_id, actor_id=actor, now=instant)
        except _UnknownCampaign:
            reject(run_id, "terminate", actor, 404, "Campaign not found.", now=instant)
        except _CampaignControlConflict:
            reject(run_id, "terminate", actor, 409, "Campaign already completed.", now=instant)
        except (sqlite3.Error, OSError, TypeError, ValueError):
            raise HTTPException(503, "Campaign control unavailable.", headers=headers) from None
        return JSONResponse(
            {"run_id": run_id, "termination_requested": True}, status_code=202, headers=headers,
        )

    return app


def redeploy_test_worker(*, actor: str, authorized: bool, storage_path: Path,
                         identity: str, qa_token: str, deploy, transport=None) -> CampaignWorker:
    """Trusted release adapter supplies authorization and a QA-scoped service token."""
    if authorized is not True or not isinstance(actor, str) or not actor.strip():
        raise PermissionError("An authorized release operator is required")
    if (identity != _IDENTITY or not isinstance(qa_token, str) or not qa_token
            or not qa_token.isascii() or not qa_token.isprintable()
            or any(c.isspace() for c in qa_token)):
        raise PermissionError("A dedicated QA worker identity and token are required")
    path = Path(storage_path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Campaign storage must be a persistent SQLite file")
    variables = {
        "UAD_DEPLOYMENT_ENVIRONMENT": "qa",
        "UAD_WORKER_IDENTITY": _IDENTITY,
        "UAD_WORKER_TOKEN": qa_token,
    }
    if deploy(target="worker", storage_path=path, variables=variables) is False:
        raise RuntimeError("Worker deployment failed")
    return CampaignWorker(path, qa_token, transport)
