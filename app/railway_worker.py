"""Independent Railway campaign worker. The application database is never mounted here."""
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3

import httpx


_IDENTITY = "UAD_DEPLOYMENT_TEST_RUNNER"
_ENDPOINT = "https://dynamicontology.com/uad-qa/validation-cycles"


@dataclass(frozen=True)
class CampaignWorker:
    storage_path: Path
    _token: str = field(repr=False)
    _transport: httpx.BaseTransport | None = field(default=None, repr=False)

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

    def submit(self, *, customer_account_id: str, package_name: str, xml_text: str) -> dict:
        # No ambient proxy settings, browser session or redirect to another deployment.
        with httpx.Client(transport=self._transport, trust_env=False, follow_redirects=False,
                          timeout=90.0) as client:
            response = client.post(
                _ENDPOINT,
                params={"customer_account_id": customer_account_id},
                headers={"Authorization": f"Bearer {self._token}"},
                json={"customer_account_id": customer_account_id,
                      "package_name": package_name, "xml_text": xml_text},
            )
            response.raise_for_status()
            return response.json()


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
