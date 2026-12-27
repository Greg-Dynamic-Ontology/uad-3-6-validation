"""Independent Railway campaign worker. The application database is never mounted here."""
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import json
import math
import re
import sqlite3

import httpx


_IDENTITY = "UAD_DEPLOYMENT_TEST_RUNNER"
_APPROVED_QA_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"
_ENDPOINT = _APPROVED_QA_ENDPOINT


class _BlockedTarget(Exception):
    """The worker must not send a request to this destination."""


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
        manifest = json.loads(path.read_text(encoding="utf-8"))
        revision = manifest.get("revision") if isinstance(manifest, dict) else None
        if not isinstance(revision, str) or not revision.strip():
            raise ValueError("A suite revision is required")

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

    def submit(self, *, customer_account_id: str, package_name: str, xml_text: str) -> dict:
        with self._qa_client() as client:
            response = client.post(
                _checked_endpoint(),
                params={"customer_account_id": customer_account_id},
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
