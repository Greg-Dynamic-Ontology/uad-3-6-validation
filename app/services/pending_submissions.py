"""IT-81. Encrypted pending reports for explicitly configured account submissions."""
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
import json
import os
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


@dataclass(frozen=True)
class PendingSubmission:
    submission_id: str
    deadline: str


def initialize_pending(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cv_pending_submissions (
        pending_submission_id TEXT PRIMARY KEY NOT NULL,
        customer_account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
        actor_id TEXT NOT NULL REFERENCES entry_users(user_account_id),
        request_key_hash TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        status TEXT NOT NULL,
        content_sha256 TEXT NOT NULL,
        policy_version TEXT NOT NULL,
        created_at TEXT NOT NULL,
        retention_deadline TEXT NOT NULL,
        content_bytes INTEGER NOT NULL CHECK (content_bytes > 0),
        nonce BLOB NOT NULL CHECK (length(nonce) = 12),
        ciphertext BLOB NOT NULL,
        UNIQUE(customer_account_id, request_key_hash)
    )""")


def pending_offers(db, *, account_id, actor_id, policy, key, now):
    """List only metadata for the authorized submitter. Never load XML on a GET."""
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        return []
    if not isinstance(key, bytes) or len(key) != 32:
        return []
    version = policy.get("version")
    if not isinstance(version, str) or not version.strip():
        return []
    limits = ("retention_seconds", "max_report_bytes", "max_account_bytes")
    if any(type(policy.get(k)) is not int or policy[k] <= 0 for k in limits):
        return []
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='cv_pending_submissions'"
    ).fetchone():
        return []
    offers = []
    for submission_id, deadline in db.execute(
        """SELECT pending_submission_id, retention_deadline
           FROM cv_pending_submissions
           WHERE customer_account_id=? AND actor_id=? AND status='pending'
             AND policy_version=? AND content_bytes BETWEEN 1 AND ?
           ORDER BY created_at, pending_submission_id""",
        (account_id, actor_id, version, policy["max_report_bytes"]),
    ):
        try:
            expires = datetime.fromisoformat(deadline)
        except (ValueError, TypeError):
            continue
        if expires.tzinfo is not None and expires > now:
            offers.append(PendingSubmission(submission_id, deadline))
    return offers


def _key_hash(request_key):
    return sha256(request_key.encode("utf-8")).hexdigest()


def existing_pending(db, account_id, actor_id, request_key, digest, now):
    row = db.execute(
        """SELECT pending_submission_id, retention_deadline, actor_id, request_digest, status
           FROM cv_pending_submissions WHERE customer_account_id=? AND request_key_hash=?""",
        (account_id, _key_hash(request_key)),
    ).fetchone()
    if row is None:
        return None
    submission_id, deadline, owner, saved_digest, status = row
    if owner != actor_id or digest != saved_digest:
        raise ValueError("This submission request identifier is already in use.")
    if status != "pending" or datetime.fromisoformat(deadline) <= now:
        raise ValueError("This pending submission is unavailable. Submit a new request.")
    return PendingSubmission(submission_id, deadline)


def retain_pending(db, *, account_id, actor_id, request_key, digest, content,
                   policy, key, now, check_report):
    """Caller holds the same write lock used for credit selection. No implicit terms."""
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        return None
    if not isinstance(key, bytes) or len(key) != 32:
        return None
    version = policy.get("version")
    if not isinstance(version, str) or not version.strip():
        return None
    seconds = policy.get("retention_seconds")
    size_limit = policy.get("max_report_bytes")
    quota = policy.get("max_account_bytes")
    if any(type(n) is not int or n <= 0 for n in (seconds, size_limit, quota)):
        return None
    if not content or len(content) > size_limit:
        return None
    try:
        deadline = (now + timedelta(seconds=seconds)).isoformat()
    except OverflowError:
        return None

    # Count all physically retained bytes, including any awaiting deletion.
    used = db.execute(
        "SELECT COALESCE(SUM(content_bytes), 0) FROM cv_pending_submissions WHERE status != 'resumed' AND "
        "customer_account_id=?", (account_id,),
    ).fetchone()[0]
    if used + len(content) > quota:
        return None
    check_report(content)
    submission_id = str(uuid4())
    content_hash = sha256(content).hexdigest()
    aad = json.dumps([account_id, submission_id, content_hash, deadline],
                     separators=(",", ":")).encode("utf-8")
    nonce = os.urandom(12)
    ciphertext = AESGCM(key).encrypt(nonce, content, aad)
    db.execute(
        """INSERT INTO cv_pending_submissions (
            pending_submission_id, customer_account_id, actor_id, request_key_hash,
            request_digest, status, content_sha256, policy_version, created_at,
            retention_deadline, content_bytes, nonce, ciphertext
        ) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)""",
        (submission_id, account_id, actor_id, _key_hash(request_key), digest,
         content_hash, version, now.isoformat(), deadline, len(content), nonce, ciphertext),
    )
    return PendingSubmission(submission_id, deadline)


def claim_pending(db, *, submission_id, account_id, actor_id, policy, key, now):
    """Authenticate the stored bytes under the caller's acceptance lock."""
    unavailable = "Pending report unavailable. Upload a new report."
    offer = next((item for item in pending_offers(
        db, account_id=account_id, actor_id=actor_id, policy=policy, key=key, now=now,
    ) if item.submission_id == submission_id), None)
    if offer is None:
        raise ValueError(unavailable)
    row = db.execute(
        """SELECT content_sha256, content_bytes, nonce, ciphertext
           FROM cv_pending_submissions WHERE pending_submission_id=?
             AND customer_account_id=? AND actor_id=? AND status='pending'
             AND content_bytes <= ? AND length(ciphertext)=content_bytes+16""",
        (submission_id, account_id, actor_id, 25 * 1024 * 1024),
    ).fetchone()
    if row is None:
        raise ValueError(unavailable)
    digest, size, nonce, ciphertext = row
    aad = json.dumps([account_id, submission_id, digest, offer.deadline],
                     separators=(",", ":")).encode("utf-8")
    try:
        content = AESGCM(key).decrypt(nonce, ciphertext, aad)
        content.decode("utf-8")
    except (InvalidTag, TypeError, ValueError):
        raise ValueError(unavailable) from None
    if len(content) != size or sha256(content).hexdigest() != digest:
        raise ValueError(unavailable)
    change_status(db, submission_id, account_id, actor_id, "pending", "resuming")
    return content


def change_status(db, submission_id, account_id, actor_id, before, after):
    updated = db.execute(
        """UPDATE cv_pending_submissions SET status=?,
                  ciphertext=CASE WHEN ?='resumed' THEN X'' ELSE ciphertext END
           WHERE pending_submission_id=? AND customer_account_id=? AND actor_id=?
             AND status=?""",
        (after, after, submission_id, account_id, actor_id, before),
    )
    if updated.rowcount != 1:
        raise ValueError("Pending submission state changed.")
