"""Bind a Railway runtime to its approved SQLite volume and GraphDB repository."""
from contextlib import closing
from dataclasses import dataclass
from hashlib import file_digest
from tempfile import TemporaryDirectory
import sqlite3
from pathlib import Path
import json
import re
from urllib.parse import urlsplit

from app.adapters.customer_rdf_store import CustomerRdfStore
from app.adapters.customer_validation_store import CustomerValidationStore


def _repository(value: str) -> str:
    """Normalize equivalent origins without accepting credentials or path aliases."""
    try:
        url = urlsplit(value)
        host = url.hostname
        port = url.port
    except (TypeError, ValueError, AttributeError):
        raise ValueError("Invalid GraphDB repository URL") from None
    if (url.scheme not in ("http", "https") or not host or url.username is not None
            or url.query or url.fragment or not re.fullmatch(r"/repositories/[\w.-]+/?", url.path)
            or url.path.rstrip("/").split("/")[-1] in (".", "..")):
        raise ValueError("Invalid GraphDB repository URL")
    host = host.rstrip(".")
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != (443 if url.scheme == "https" else 80):
        host += f":{port}"
    return f"{url.scheme}://{host}{url.path.rstrip('/')}"


@dataclass(frozen=True)
class StorageBinding:
    volume_id: str
    sqlite_path: Path
    repository_url: str
    environment: str

    def publish_credit_provenance(self, *, event_id: int, graph_iri: str, actor_id: str):
        """Publish a committed event using only this deployment's ledger and repository."""
        from app.services.validation_credits import publish_credit_provenance

        return publish_credit_provenance(
            store=self.sqlite(self.sqlite_path),
            destination=self.graphdb(self.repository_url, graph_iri=graph_iri),
            event_id=event_id,
            actor_id=actor_id,
        )

    def verify_endpoint(self, endpoint: str) -> None:
        repository = self.repository_url.rsplit("/", 1)[1]
        if _repository(f"{endpoint}/repositories/{repository}") != self.repository_url:
            raise ValueError("GraphDB endpoint outside deployment")

    def sqlite(self, path: str | Path) -> CustomerValidationStore:
        if Path(path).resolve() != self.sqlite_path:
            raise PermissionError("SQLite target outside deployment")
        return CustomerValidationStore(self.sqlite_path)

    def graphdb(self, repository_url: str, *, graph_iri: str) -> CustomerRdfStore:
        if _repository(repository_url) != self.repository_url:
            raise PermissionError("GraphDB target outside deployment")
        return CustomerRdfStore(self.repository_url, graph_iri)


def _resolve(target, environment: str) -> StorageBinding:
    volume = target.get("volume_id")
    if not isinstance(volume, str) or not volume.strip():
        raise ValueError("Missing SQLite volume")
    if not target.get("mount_path") or not target.get("sqlite_path"):
        raise ValueError("Missing SQLite configuration")
    mount = Path(target["mount_path"])
    path = Path(target["sqlite_path"])
    if not mount.is_absolute() or not path.is_absolute():
        raise ValueError("SQLite paths must be absolute")
    mount, path = mount.resolve(), path.resolve()
    if mount not in path.parents:
        raise ValueError("SQLite database outside its persistent volume")
    return StorageBinding(volume.strip(), path, _repository(target.get("repository_url", "")), environment)


def bind_storage(*, environment: str, inventory) -> StorageBinding:
    """Compare trusted deployment metadata without opening or creating either store."""
    if environment not in ("production", "qa"):
        raise ValueError("Unknown deployment environment")
    if not all(inventory.get(name) for name in ("production", "qa")):
        raise ValueError("Incomplete deployment storage inventory")
    other = "qa" if environment == "production" else "production"
    own = _resolve(inventory[environment], environment)
    peer = _resolve(inventory[other], other)
    if (own.volume_id == peer.volume_id or own.sqlite_path == peer.sqlite_path
            or (own.sqlite_path.exists() and peer.sqlite_path.exists()
                and own.sqlite_path.samefile(peer.sqlite_path))):
        raise ValueError("Shared SQLite storage target")
    if own.repository_url == peer.repository_url:
        raise ValueError("Shared GraphDB repository")
    return own


def startup_storage(settings) -> StorageBinding | None:
    """Validate Railway settings before probing services or opening stores."""
    environment = settings.get("UAD_DEPLOYMENT_ENVIRONMENT", "").strip().lower()
    key = "UAD_RAILWAY_STORAGE_INVENTORY"
    if environment not in ("qa", "production") and not any(name in settings for name in (
        key, "RAILWAY_ENVIRONMENT_ID", "RAILWAY_PROJECT_ID", "UAD_GRAPHDB_REPOSITORY_URL",
    )):
        return None
    if environment not in ("production", "qa"):
        raise ValueError("Unknown deployment environment")
    try:
        inventory = json.loads(settings.get(key, ""))
    except ValueError:
        raise ValueError("Missing or invalid deployment storage inventory") from None
    if not isinstance(inventory, dict) or not all(
        isinstance(inventory.get(name), dict) for name in ("production", "qa")
    ):
        raise ValueError("Incomplete deployment storage inventory")
    try:
        binding = bind_storage(environment=environment, inventory=inventory)
        path = Path(settings.get("UAD_CUSTOMER_STORE", ""))
        if not path.is_absolute() or path.resolve() != binding.sqlite_path:
            raise ValueError("Missing or unauthorized SQLite target")
    except (OSError, RuntimeError, TypeError):
        raise ValueError("Invalid SQLite storage configuration") from None
    if _repository(settings.get("UAD_GRAPHDB_REPOSITORY_URL", "")) != binding.repository_url:
        raise ValueError("GraphDB repository outside deployment")
    return binding


def refresh_qa(*, binding: StorageBinding, source_environment: str, source_kind: str, importer):
    """Run the trusted synthetic fixture loader only against the QA binding.

    The application supplies the loader for its approved dataset. No request
    paths, archives or backup locations are forwarded to it.
    """
    if binding.environment != "qa":
        raise PermissionError("QA refresh requires a QA destination")
    if (source_environment, source_kind) != ("synthetic", "fixtures"):
        raise PermissionError("QA refresh accepts only approved synthetic fixtures")
    return importer(binding=binding)


def _deployment_storage(environment: str, inventory):
    """Read trusted Railway snapshots. Service revisions may change independently."""
    binding = bind_storage(environment=environment, inventory=inventory)
    volumes = set()
    for name in ("production", "qa"):
        target = inventory[name]
        for component, service, key in (
            ("sqlite", "app", "volume_id"),
            ("graphdb", "graphdb", "graphdb_volume_id"),
        ):
            volume = target.get(key)
            if not isinstance(volume, str) or not volume.strip() or volume.strip() in volumes:
                raise ValueError(f"Missing or shared {component} volume")
            volumes.add(volume.strip())
            if target.get(f"{component}_consumers") != [f"{name}-{service}"]:
                raise ValueError(f"Unauthorized {component} volume attachment")
            if target.get(f"{component}_public") is not False:
                raise ValueError(f"Private {component} access required")
        host = urlsplit(target["repository_url"]).hostname
        if not host.rstrip(".").endswith(".railway.internal"):
            raise ValueError("GraphDB requires a Railway private endpoint")

    target = inventory[environment]
    data = target.get("graphdb_mount_path")
    if not isinstance(data, (str, Path)) or not Path(data).is_absolute():
        raise ValueError("Missing or invalid GraphDB data mount")
    return (binding, Path(target["mount_path"]).resolve(),
            target["graphdb_volume_id"].strip(), Path(data).resolve())


def verify_redeployment(*, environment: str, before, after) -> StorageBinding:
    """Require the same private storage identities across service replacements."""
    original = _deployment_storage(environment, before)
    current = _deployment_storage(environment, after)
    if current != original:
        raise ValueError("Persistent storage changed during redeployment")
    return current[0]


def _snapshot_digest(path: Path) -> bytes:
    with path.open("rb") as image:
        return file_digest(image, "sha256").digest()


def migrate_with_verified_backup(*, source: Path, environment: str, revision: str,
                                 protect, restore, migrate):
    """Run under the operator's maintenance window with application writers paused.

    The protected archive must persist the exact snapshot or raise. Its restore
    adapter must return a standalone SQLite file for the same environment/revision.
    """
    if environment not in ("qa", "production") or not revision.strip():
        raise ValueError("A target environment and migration revision are required")
    source = Path(source).resolve(strict=True)
    with TemporaryDirectory() as directory, closing(
        sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
    ) as live:
        version = live.execute("PRAGMA data_version").fetchone()
        snapshot = Path(directory) / "snapshot.sqlite3"
        restored = Path(directory) / "restore.sqlite3"
        # SQLite's online backup includes committed pages still in the source WAL.
        with closing(sqlite3.connect(snapshot)) as target:
            live.backup(target)
            # Make the archived copy self-contained without changing live WAL mode.
            if target.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise RuntimeError("Could not create a standalone SQLite snapshot")
        expected = _snapshot_digest(snapshot)
        key = dict(environment=environment, revision=revision)
        if protect(**key, snapshot=snapshot) is False:
            raise RuntimeError("Archive rejected the backup")
        if restore(**key, destination=restored) is False:
            raise RuntimeError("Archive could not restore the backup")

        # Compare every page, including ledger and publication receipts. Row
        # counts and SQLite structural checks alone miss valid but altered rows.
        if (restored.is_symlink() or not restored.is_file()
                or restored.samefile(source) or restored.samefile(snapshot)
                or any(restored.parent.glob(restored.name + "-*"))
                or _snapshot_digest(restored) != expected):
            raise ValueError("Isolated restore differs from the SQLite snapshot")
        with closing(sqlite3.connect(restored.as_uri() + "?mode=ro", uri=True)) as check:
            if check.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("Restored SQLite database failed integrity checks")
            if check.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("Restored SQLite database has broken references")
            check.execute("SELECT customer_account_id FROM entry_accounts LIMIT 1")
            check.execute("SELECT event_id, document FROM cv_credit_history LIMIT 1")
        if live.execute("PRAGMA data_version").fetchone() != version:
            raise RuntimeError("Database changed during verification. Repeat the backup.")
    return migrate()
