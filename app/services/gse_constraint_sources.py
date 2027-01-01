"""Govern authoritative source evidence for GSE constraints."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Mapping, Protocol, TypeVar

from rdflib import Graph, Literal, Namespace, RDF, URIRef


class AmbiguousGseAuthorityError(ValueError):
    """Raised when governed evidence cannot establish GSE authority."""


class AuthoritativeGseConstraintSourceEvidence(Protocol):
    source_document_name: str
    source_version: str
    issuing_authorities: frozenset[str]
    acquisition_location: str
    content_digest: str
    constraint_ids: tuple[str, ...]


class VersionedGseConstraintReleaseEvidence(
    AuthoritativeGseConstraintSourceEvidence,
    Protocol,
):
    constraint_definitions: tuple[tuple[str, str], ...]


class GseConstraintSourceRepository(Protocol):
    def save(self, registered_source: object) -> None: ...


class GseAuthorityGovernanceReview(Protocol):
    def record(self, **event: object) -> None: ...


class GseConstraintSourceCandidate(Protocol):
    acquisition_location: str


SourceCandidate = TypeVar(
    "SourceCandidate",
    bound=GseConstraintSourceCandidate,
)


class ClassifiedGseConstraintGovernanceRecord(Protocol):
    canonical_constraint_id: str
    gse_classification: str
    issuing_authorities: frozenset[str]
    source_document_name: str
    source_version: str
    content_digest: str
    source_sheet: str
    source_row: int


GovernanceRecord = TypeVar(
    "GovernanceRecord",
    bound=ClassifiedGseConstraintGovernanceRecord,
)


class GseConstraintGovernanceRepository(Protocol[GovernanceRecord]):
    def get_governance_record(
        self,
        canonical_constraint_id: str,
        source_version: str,
    ) -> GovernanceRecord | None: ...


@dataclass(frozen=True)
class RegisteredGseConstraintSource:
    """One governed source classified from its explicit issuer evidence."""

    source_document_name: str
    source_version: str
    issuing_authorities: frozenset[str]
    acquisition_location: str
    content_digest: str
    gse_classification: str
    constraint_classifications: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class RegisteredCanonicalGseConstraintSet:
    """One canonical release with all authoritative acquisition provenance."""

    source_document_name: str
    source_version: str
    issuing_authorities: frozenset[str]
    content_digest: str
    gse_classification: str
    canonical_constraint_ids: tuple[str, ...]
    acquisition_locations: tuple[str, ...]
    constraint_definitions: tuple[tuple[str, str], ...] = ()


def discover_authoritative_gse_constraint_sources(
    candidate_sources: tuple[SourceCandidate, ...],
) -> tuple[SourceCandidate, ...]:
    """Return only candidates acquired from governed GSE source roots."""

    authoritative_roots = (
        "/specs/fanniemae/",
        "/specs/freddiemac/",
    )
    return tuple(
        candidate
        for candidate in candidate_sources
        if any(
            root
            in (
                "/"
                + candidate.acquisition_location
                .replace("\\", "/")
                .strip("/")
                .casefold()
                + "/"
            )
            for root in authoritative_roots
        )
    )


def register_canonical_gse_constraint_set(
    source_evidence: tuple[AuthoritativeGseConstraintSourceEvidence, ...],
    repository: GseConstraintSourceRepository,
) -> RegisteredCanonicalGseConstraintSet:
    """Register identical authoritative copies as one shared GSE release."""

    if not source_evidence:
        raise ValueError("At least one authoritative source copy is required.")
    authoritative_evidence = (
        discover_authoritative_gse_constraint_sources(source_evidence)
    )
    if len(authoritative_evidence) != len(source_evidence):
        raise ValueError(
            "Every source copy must come from an authoritative GSE root."
        )

    signatures = {
        (
            evidence.source_document_name,
            evidence.source_version,
            evidence.issuing_authorities,
            evidence.content_digest,
            evidence.constraint_ids,
        )
        for evidence in authoritative_evidence
    }
    if len(signatures) != 1:
        raise ValueError(
            "Canonical copies must describe the same governed release."
        )

    first = authoritative_evidence[0]
    joint_issuers = frozenset({"fannie_mae", "freddie_mac"})
    if first.issuing_authorities != joint_issuers:
        raise ValueError(
            "A canonical joint release requires both GSEs as issuers."
        )

    registered_set = RegisteredCanonicalGseConstraintSet(
        source_document_name=first.source_document_name,
        source_version=first.source_version,
        issuing_authorities=first.issuing_authorities,
        content_digest=first.content_digest,
        gse_classification="shared",
        canonical_constraint_ids=tuple(dict.fromkeys(first.constraint_ids)),
        acquisition_locations=tuple(
            dict.fromkeys(
                evidence.acquisition_location
                for evidence in authoritative_evidence
            )
        ),
        constraint_definitions=getattr(
            first,
            "constraint_definitions",
            (),
        ),
    )
    repository.save(registered_set)
    return registered_set


def register_versioned_gse_constraint_sets(
    release_evidence: tuple[VersionedGseConstraintReleaseEvidence, ...],
    repository: GseConstraintSourceRepository,
) -> tuple[RegisteredCanonicalGseConstraintSet, ...]:
    """Register each governed release without rewriting another version."""

    registered_sets: list[RegisteredCanonicalGseConstraintSet] = []
    release_identities: set[tuple[str, str]] = set()
    for evidence in release_evidence:
        release_identity = (
            evidence.source_version,
            evidence.content_digest,
        )
        if release_identity in release_identities:
            raise ValueError(
                "Each versioned release identity may be registered once."
            )
        release_identities.add(release_identity)
        registered_sets.append(
            register_canonical_gse_constraint_set(
                (evidence,),
                repository,
            )
        )
    return tuple(registered_sets)


def get_classified_gse_constraint_governance_record(
    canonical_constraint_id: str,
    source_version: str,
    repository: GseConstraintGovernanceRepository[GovernanceRecord],
) -> GovernanceRecord:
    """Return one classified constraint's exact authoritative evidence."""

    governance_record = repository.get_governance_record(
        canonical_constraint_id,
        source_version,
    )
    if governance_record is None:
        raise LookupError(
            "No governance record exists for the requested constraint "
            "and source version."
        )
    if governance_record.canonical_constraint_id != canonical_constraint_id:
        raise ValueError("The repository returned another constraint.")
    if governance_record.source_version != source_version:
        raise ValueError("The repository returned another source version.")
    if (
        not governance_record.gse_classification
        or not governance_record.issuing_authorities
        or not governance_record.source_document_name
        or not governance_record.content_digest
        or not governance_record.source_sheet
        or governance_record.source_row < 1
    ):
        raise ValueError(
            "The classified constraint governance record is incomplete."
        )
    return governance_record


def register_authoritative_gse_constraint_source(
    source_evidence: AuthoritativeGseConstraintSourceEvidence,
    repository: GseConstraintSourceRepository,
    governance_review: GseAuthorityGovernanceReview | None = None,
) -> RegisteredGseConstraintSource:
    """Classify a source from explicit issuer evidence, never its folder."""

    classifications_by_issuers = {
        frozenset({"fannie_mae", "freddie_mac"}): "shared",
        frozenset({"fannie_mae"}): "fannie_mae_only",
        frozenset({"freddie_mac"}): "freddie_mac_only",
    }
    try:
        classification = classifications_by_issuers[
            source_evidence.issuing_authorities
        ]
    except KeyError as error:
        if governance_review is not None:
            governance_review.record(
                event_type="ambiguous-gse-authority",
                source_document_name=source_evidence.source_document_name,
                source_version=source_evidence.source_version,
                acquisition_location=source_evidence.acquisition_location,
                content_digest=source_evidence.content_digest,
            )
        raise AmbiguousGseAuthorityError(
            "Authoritative GSE source registration requires explicit "
            "evidence of Fannie Mae, Freddie Mac, or both as issuers."
        ) from error
    if not source_evidence.source_document_name.strip():
        raise ValueError("An authoritative source document name is required.")
    if not source_evidence.source_version.strip():
        raise ValueError("An authoritative source version is required.")
    if not source_evidence.content_digest.strip():
        raise ValueError("An authoritative source content digest is required.")

    registered_source = RegisteredGseConstraintSource(
        source_document_name=source_evidence.source_document_name,
        source_version=source_evidence.source_version,
        issuing_authorities=source_evidence.issuing_authorities,
        acquisition_location=source_evidence.acquisition_location,
        content_digest=source_evidence.content_digest,
        gse_classification=classification,
        constraint_classifications=tuple(
            (constraint_id, classification)
            for constraint_id in source_evidence.constraint_ids
        ),
    )
    repository.save(registered_source)
    return registered_source

# IT-60 governed workbook reading


CFG = Namespace("https://dynamicontology.com/uad36/configuration#")
APP_CONFIGURATION_TYPE = CFG.ApplicationConfiguration
REQUIRED_CONSTRAINT_HEADERS = frozenset(
    {
        "Unique ID",
        "Primary Data Element",
        "Message ID",
        "Rule Logic",
        " xPath",
    }
)


class GovernedWorkbookConfigurationError(ValueError):
    """Raised when configured governed workbook selection is invalid."""


@dataclass(frozen=True)
class ActiveComplianceWorkbookRows:
    """Rows read from the configured active GSE workbook worksheet."""

    workbook_path: Path
    worksheet_name: str
    rows: tuple[Mapping[str, str], ...]
    row_numbers: tuple[int, ...] = ()
    digest: str = ""


def _one_object(
    graph: Graph,
    subject: URIRef,
    predicate: URIRef,
    *,
    setting_name: str,
) -> URIRef | Literal:
    values = tuple(graph.objects(subject, predicate))
    if len(values) != 1:
        raise ValueError(
            f"Configuration must provide exactly one {setting_name}; "
            f"found {len(values)}."
        )
    return values[0]


def _read_active_workbook_settings(
    configuration_path: str | Path,
) -> tuple[Path, str]:
    config_path = Path(configuration_path).expanduser().resolve()
    if not config_path.is_file():
        raise FileNotFoundError(
            f"UAD configuration file does not exist: {config_path}"
        )

    graph = Graph()
    graph.parse(config_path, format="turtle")
    applications = tuple(graph.subjects(RDF.type, APP_CONFIGURATION_TYPE))
    if len(applications) != 1:
        raise ValueError(
            "Configuration must identify exactly one application configuration; "
            f"found {len(applications)}."
        )
    application = applications[0]

    collection = _one_object(
        graph,
        application,
        CFG.hasSourceWorkbooks,
        setting_name="source workbook collection",
    )
    active_source = _one_object(
        graph,
        application,
        CFG.activeComplianceSource,
        setting_name="active compliance source",
    )
    if active_source not in set(graph.objects(collection, CFG.containsWorkbook)):
        raise ValueError(
            "The active compliance source must be a member of the configured "
            "source workbook collection."
        )

    workbook_location = _one_object(
        graph,
        active_source,
        CFG.sourceFileLocation,
        setting_name="active workbook file location",
    )
    worksheet_name = _one_object(
        graph,
        active_source,
        CFG.ruleDataSheetName,
        setting_name="active workbook rule data worksheet",
    )
    if not isinstance(workbook_location, Literal):
        raise ValueError("The active workbook location must be a literal path.")
    if not isinstance(worksheet_name, Literal):
        raise ValueError("The active workbook worksheet name must be a literal.")

    path = Path(str(workbook_location)).expanduser()
    if not path.is_absolute():
        path = (config_path.parent / path).resolve()
    else:
        path = path.resolve()
    sheet = str(worksheet_name).strip()
    if not sheet:
        raise ValueError("The active workbook worksheet name cannot be blank.")
    return path, sheet


def _cell_value_as_text(value: object, number_format: str) -> str:
    """Return stable text, respecting simple Excel zero-padding formats."""

    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        fmt = number_format.split(";", maxsplit=1)[0].strip()
        # Preserve leading zeroes for numeric identifiers when the source cell
        # uses an explicit Excel mask such as 0000.0000.
        if fmt and all(ch in "0#.?," for ch in fmt) and "." in fmt:
            integer_mask, fraction_mask = fmt.split(".", maxsplit=1)
            decimals = len(fraction_mask)
            try:
                number = Decimal(str(value))
                rendered = f"{number:.{decimals}f}"
                integer_part, fraction_part = rendered.split(".", maxsplit=1)
                required_integer_digits = sum(ch == "0" for ch in integer_mask)
                sign = "-" if integer_part.startswith("-") else ""
                digits = integer_part.lstrip("-")
                integer_part = sign + digits.zfill(required_integer_digits)
                if decimals:
                    return f"{integer_part}.{fraction_part}"
                return integer_part
            except (InvalidOperation, ValueError):
                pass
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    return str(value)


def read_active_compliance_workbook_rows(
    configuration_path: str | Path,
) -> ActiveComplianceWorkbookRows:
    """Read all governed constraint rows from the configured active workbook.

    The RDF configuration selects one active workbook and its rule-data sheet.
    The worksheet header row is located by its governed column names so title
    or note rows above the table do not shift interpretation. Every cell value
    is returned as text; no CSV conversion or numeric ID coercion is performed.
    """

    workbook_path, worksheet_name = _read_active_workbook_settings(
        configuration_path
    )
    if workbook_path.suffix.casefold() not in {".xlsx", ".xlsm"}:
        raise ValueError(
            "The configured compliance source must be an .xlsx or .xlsm workbook."
        )
    if not workbook_path.is_file():
        raise FileNotFoundError(
            f"Configured compliance workbook does not exist: {workbook_path}"
        )

    from openpyxl import load_workbook

    content = workbook_path.read_bytes()
    workbook = load_workbook(
        BytesIO(content),
        read_only=True,
        data_only=True,
        keep_vba=False,
    )
    try:
        if worksheet_name not in workbook.sheetnames:
            raise GovernedWorkbookConfigurationError(
                f"Configured worksheet {worksheet_name!r} is not present in "
                f"{workbook_path.name}; available worksheets: "
                f"{', '.join(workbook.sheetnames)}"
            )
        worksheet = workbook[worksheet_name]
        header_row_number: int | None = None
        headers: tuple[str, ...] = ()
        for row_number, cells in enumerate(
            worksheet.iter_rows(),
            start=1,
        ):
            candidate = tuple(
                str(cell.value) if cell.value is not None else ""
                for cell in cells
            )
            if REQUIRED_CONSTRAINT_HEADERS.issubset(candidate):
                header_row_number = row_number
                headers = candidate
                break
        if header_row_number is None:
            raise ValueError(
                "Configured worksheet does not contain the required governed "
                "constraint headers: "
                + ", ".join(sorted(REQUIRED_CONSTRAINT_HEADERS))
            )

        rows: list[Mapping[str, str]] = []
        locations = []
        for number, cells in enumerate(worksheet.iter_rows(min_row=header_row_number + 1),
                                       start=header_row_number + 1):
            values = tuple(
                _cell_value_as_text(cell.value, cell.number_format)
                for cell in cells
            )
            if not any(value.strip() for value in values):
                continue
            record = {
                header: values[index] if index < len(values) else ""
                for index, header in enumerate(headers)
                if header
            }
            locations.append(number)
            rows.append(record)
        return ActiveComplianceWorkbookRows(
            workbook_path=workbook_path,
            worksheet_name=worksheet_name,
            rows=tuple(rows), row_numbers=tuple(locations), digest=sha256(content).hexdigest(),
        )
    finally:
        workbook.close()


def inventory_constraint_sources(*, configuration_path: str | Path) -> dict:
    """Inventory the published rule sheet without coercing or merging IDs."""
    source = read_active_compliance_workbook_rows(configuration_path)
    rows = []
    locations = {}
    blanks = []
    for number, fields in zip(source.row_numbers, source.rows, strict=True):
        key = fields["Unique ID"]
        rows.append({"sheet": source.worksheet_name, "row": number,
                     "raw_id": key, "fields": dict(fields)})
        if key.strip():
            locations.setdefault(key, []).append(number)
        else:
            blanks.append(number)
    return {
        "workbook": str(source.workbook_path),
        "digest": source.digest,
        "worksheet": source.worksheet_name,
        "workbook_rows": rows,
        "blank_ids": blanks,
        "duplicates": {k: v for k, v in locations.items() if len(v) > 1},
    }


def request_release_generation(*, inventory, discrepancies, approved_mapping, publish):
    """Publish only after every flagged physical row has a reviewed disposition.

    The caller supplies approved row-to-key assignments for this worksheet.
    An explicit discrepancy takes precedence over a generic identifier reason.
    """
    reasons = {number: "blank_identifier" for number in inventory["blank_ids"]}
    for numbers in inventory["duplicates"].values():
        for number in numbers:
            reasons[number] = "repeated_identifier"
    reasons.update(discrepancies)

    mapping = approved_mapping or {}
    blocked = {}
    for number, reason in reasons.items():
        disposition = mapping.get(number)
        if not isinstance(disposition, str) or not disposition.strip():
            blocked[number] = reason

    if not blocked:
        publish(inventory=inventory, approved_mapping=mapping)
    return {"blocked_rows": blocked}


def freeze_approved_specification(*, inventory, mapping_revision, approved_mapping):
    """Snapshot the reviewed row assignments in a deterministic JSON-ready manifest."""
    rows = [record["row"] for record in inventory["workbook_rows"]]
    if not rows or len(set(rows)) != len(rows) or set(rows) != set(approved_mapping):
        raise ValueError("Each workbook row must have exactly one reviewed assignment.")
    if not isinstance(mapping_revision, str) or not mapping_revision.strip():
        raise ValueError("A mapping revision is required.")
    if any(not isinstance(key, str) or not key.strip() for key in approved_mapping.values()):
        raise ValueError("Reviewed assignments require nonblank constraint keys.")

    return {
        "workbook_digest": inventory["digest"],
        "worksheet": inventory["worksheet"],
        "mapping_revision": mapping_revision,
        "included_constraint_keys": sorted(set(approved_mapping.values())),
        "row_assignments": [
            {"row": number, "constraint_key": approved_mapping[number]}
            for number in sorted(rows)
        ],
    }


def approval_matches(manifest, *, inventory, mapping_revision, approved_mapping):
    """Compare the current revision with the previously approved snapshot."""
    try:
        current = freeze_approved_specification(
            inventory=inventory,
            mapping_revision=mapping_revision,
            approved_mapping=approved_mapping,
        )
    except (KeyError, TypeError, ValueError):
        return False
    return manifest == current


def inventory_agency_xml(*, root: str | Path, versions: Mapping[str, str]) -> list[dict]:
    """Inventory Appendix D-1 XML, using agency defaults for unversioned filenames."""
    import re

    records = []
    for agency, default_version in sorted(versions.items()):
        directory = Path(root) / agency
        paths = sorted(directory.glob("Appendix D-1 */**/*.xml"), key=lambda p: p.as_posix())
        if not paths:
            raise FileNotFoundError(f"No Appendix D-1 XML samples in {directory}")
        for path in paths:
            relative = path.relative_to(directory).as_posix()
            suffix = re.search(r"_(v\d+(?:\.\d+)*)$", path.stem)
            version = suffix.group(1) if suffix else default_version
            if not version or not version.strip():
                raise ValueError(f"Missing sample version for {path}")
            digest = sha256(path.read_bytes()).hexdigest()
            identity = "\0".join((agency, relative, version, digest))
            records.append({
                "source_id": sha256(identity.encode("utf-8")).hexdigest(),
                "agency": agency,
                "relative_path": relative,
                "version": version,
                "digest": digest,
                "baseline": {},
                "coverage": {},
            })
    return records


def _xpath_bindings(tree):
    bindings = dict(tree.getroot().nsmap)
    default = bindings.pop(None, None)
    if default:
        prefix = "_default"
        while prefix in bindings:
            prefix += "_"
        bindings[prefix] = default
    return bindings


def _xpath_name(name, bindings):
    """Convert an expanded XML name to a replayable XPath name."""
    if not name.startswith("{"):
        return name
    uri, local = name[1:].split("}", 1)
    for prefix, namespace in bindings.items():
        if namespace == uri:
            return f"{prefix}:{local}"
    prefix = f"ns{len(bindings)}"
    while prefix in bindings:
        prefix += "_"
    bindings[prefix] = uri
    return f"{prefix}:{local}"


def _indexed_path(node, bindings):
    steps = []
    while node is not None:
        step = _xpath_name(node.tag, bindings)
        parent = node.getparent()
        if parent is not None:
            siblings = parent.findall(node.tag)
            if len(siblings) > 1:
                step += f"[{siblings.index(node) + 1}]"
        steps.append(step)
        node = parent
    return "/" + "/".join(reversed(steps))


def _agency_occurrences(tree, path):
    """Evaluate approved XPath before recording absolute occurrence locations."""
    import re
    from lxml import etree

    if not isinstance(path, str) or not path.strip():
        raise ValueError("Missing path")
    path = path.strip()
    if path.startswith("../"):
        path = "//" + path[3:].removesuffix("/")
    if not path.startswith("/") or path.startswith("///"):
        raise ValueError("Expected an absolute or Appendix H-1 path")

    bindings = _xpath_bindings(tree)
    if None in tree.getroot().nsmap:
        # Only unprefixed element steps inherit the workbook's default namespace.
        # Keep quoted literals, explicit prefixes and attribute names intact.
        prefix = next(reversed(bindings))
        path = re.sub(
            r"""'[^']*'|"[^"]*"|(?<=/)([A-Za-z_][\w.-]*)(?=\s*(?:/|\[|$))""",
            lambda m: f"{prefix}:{m[1]}" if m[1] else m[0], path,
        )

    matches = tree.xpath(path, namespaces=bindings)
    if not isinstance(matches, list):
        raise ValueError("Path must select elements or attributes")
    paths = []
    for match in matches:
        if getattr(match, "is_attribute", False):
            parent = _indexed_path(match.getparent(), bindings)
            paths.append(parent + "/@" + _xpath_name(match.attrname, bindings))
        elif isinstance(match, etree._Element) and isinstance(match.tag, str):
            paths.append(_indexed_path(match, bindings))
        else:
            raise ValueError("Path must select elements or attributes")
    return paths, bindings


def plan_applicability(*, root, inventory, constraints, reviewed_non_applicability):
    """Return one decision per constraint and source before variant generation."""
    from lxml import etree

    matrix = []
    seen = set()
    for source in inventory:
        source_id = source["source_id"]
        if source_id in seen:
            raise ValueError("Duplicate source identity")
        seen.add(source_id)
        file = Path(root) / source["agency"] / source["relative_path"]
        try:
            content = file.read_bytes()
            if sha256(content).hexdigest() != source["digest"]:
                raise ValueError("Source digest changed")
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            tree = etree.parse(BytesIO(content), parser)
        except (OSError, etree.XMLSyntaxError, ValueError) as error:
            tree = None
            failure = f"Cannot verify XML source: {error}"

        for key, path in constraints.items():
            row = {"constraint_key": key, "source_id": source_id, "status": "BLOCKED"}
            matrix.append(row)
            if tree is None:
                row["reason"] = failure
                continue
            try:
                occurrences, row["namespaces"] = _agency_occurrences(tree, path)
            except (etree.XPathError, ValueError) as error:
                row["reason"] = f"Unresolved path: {error}"
                continue

            review = reviewed_non_applicability.get((key, source_id))
            if occurrences:
                row.update(status="APPLICABLE", occurrences=occurrences)
            elif isinstance(review, str) and review.strip():
                row.update(status="NOT APPLICABLE", reason=review)
            else:
                row["reason"] = "No matching occurrences and no reviewed reason"
    return matrix


def establish_baseline(*, root, source, build, validate):
    """Validate the inventoried bytes and replace stale evidence before any I/O."""
    from collections import Counter

    blocked = {"build": build, "status": "BLOCKED", "reason": "Baseline validation incomplete"}
    source["baseline"] = blocked
    path = Path(root) / source["agency"] / source["relative_path"]
    try:
        content = path.read_bytes()
    except OSError:
        blocked["reason"] = "Original XML unavailable"
        return
    if sha256(content).hexdigest() != source["digest"]:
        blocked["reason"] = "Original XML no longer matches its inventory digest"
        return

    try:
        findings = validate(content, build=build)
    except TimeoutError:
        blocked["reason"] = "Baseline validation timed out"
        return
    except OSError:
        blocked["reason"] = "Baseline validation service unavailable"
        return
    if not isinstance(findings, (list, tuple)):
        blocked["reason"] = "Baseline findings unavailable"
        return

    counts = Counter()
    for finding in findings:
        if not isinstance(finding, Mapping):
            blocked["reason"] = "Invalid baseline finding"
            return
        key = tuple(finding.get(field) for field in ("finding_id", "severity", "data_location"))
        if not all(isinstance(value, str) and value.strip() for value in key):
            blocked["reason"] = "Baseline finding lacks an identifier, severity or path"
            return
        counts[key] += 1

    source["baseline"] = {
        "build": build,
        "status": "READY",
        "findings": [
            {"finding_id": identifier, "severity": severity, "data_location": location, "count": count}
            for (identifier, severity, location), count in sorted(counts.items())
        ],
    }


def _variant_xml_diff(original_xml, derived_xml):
    """Record element value and attribute edits at their original occurrence paths."""
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    original = etree.parse(BytesIO(original_xml), parser)
    derived = etree.parse(BytesIO(derived_xml), parser)
    if original.docinfo.doctype or derived.docinfo.doctype:
        raise ValueError("Document type declarations are unsupported")

    bindings = _xpath_bindings(original)
    edits = []
    for old, new in zip(original.iter(), derived.iter(), strict=True):
        if old.tag != new.tag or len(old) != len(new) or old.tail != new.tail:
            raise ValueError("Unexpected XML structure or inter-element text change")
        if not isinstance(old.tag, str):
            if etree.tostring(old) != etree.tostring(new):
                raise ValueError("Unexpected XML comment or instruction change")
            continue
        if old.text == new.text and old.attrib == new.attrib:
            continue
        path = _indexed_path(old, bindings)
        if old.text != new.text:
            edits.append({"path": path, "before": old.text, "after": new.text})
        for name in sorted(set(old.attrib) | set(new.attrib)):
            if old.get(name) != new.get(name):
                edits.append({"path": f"{path}/@{_xpath_name(name, bindings)}", "before": old.get(name), "after": new.get(name)})
    return edits


def _finding_counts(findings):
    from collections import Counter

    counts = Counter()
    for finding in findings:
        key = (finding["finding_id"], finding["severity"], finding["data_location"])
        count = finding["count"]
        if type(count) is not int or count < 1 or not all(isinstance(v, str) and v.strip() for v in key):
            raise ValueError("Invalid finding evidence")
        counts[key] += count
    return counts


def compare_target_variant(*, original_xml, derived_xml, approved_edits,
                           baseline, variant, expected_additions, expected_removals=()):
    """Check the independently observed edits and the complete finding multiset."""
    from lxml import etree

    if (not baseline or not variant or baseline.get("status") != "READY"
            or variant.get("status") != "READY" or not baseline.get("build")
            or baseline["build"] != variant.get("build")):
        return {"status": "BLOCKED", "reason": "Ready evidence for the same build is required"}
    try:
        edits = _variant_xml_diff(original_xml, derived_xml)
    except (etree.XMLSyntaxError, ValueError) as error:
        return {"status": "FAIL", "reason": str(error)}

    result = {"status": "FAIL", "xml_diff": edits}
    if not edits or sorted(edits, key=lambda e: e["path"]) != sorted(approved_edits, key=lambda e: e["path"]):
        return {**result, "reason": "XML changes differ from the approved edits"}
    try:
        original = _finding_counts(baseline["findings"])
        additions = _finding_counts(expected_additions)
        removals = _finding_counts(expected_removals)
        observed = _finding_counts(variant["findings"])
    except (KeyError, TypeError, ValueError):
        return {**result, "status": "BLOCKED", "reason": "Incomplete finding evidence"}
    # Counter subtraction drops negative counts, so verify each removal first.
    if removals - original:
        return {**result, "reason": "Expected removals exceed baseline occurrences"}
    if removals & additions:
        return {**result, "reason": "A finding cannot be both removed and added"}
    expected = original - removals + additions
    if observed != expected:
        return {**result, "reason": "Findings differ from the approved baseline changes"}
    return {"status": "PASS", "xml_diff": edits}


def plan_occurrence_variants(*, original_xml: bytes, pair: Mapping,
                             variants: Mapping[str, str]) -> list[dict]:
    """Produce independent XML documents for each indexed element and variant."""
    from lxml import etree

    if pair["status"] != "APPLICABLE":
        raise ValueError("Variants require an applicable constraint and source pair")
    paths = pair["occurrences"]
    if not paths or len(set(paths)) != len(paths):
        raise ValueError("Expected distinct occurrence paths")

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.parse(BytesIO(original_xml), parser)
    if tree.docinfo.doctype:
        raise ValueError("Document type declarations are unsupported")
    namespaces = pair.get("namespaces") or _xpath_bindings(tree)
    cases = []
    for path in paths:
        matches = tree.xpath(path, namespaces=namespaces)
        if len(matches) != 1:
            raise ValueError(f"Expected exactly one occurrence at {path}")
        match = matches[0]
        attribute = getattr(match, "attrname", None)
        target = match.getparent() if attribute else match
        if not isinstance(target, etree._Element):
            raise ValueError(f"Unsupported occurrence at {path}")
        identity = "\0".join((pair["source_id"], pair["constraint_key"], path))
        occurrence_key = sha256(identity.encode("utf-8")).hexdigest()
        before = target.get(attribute) if attribute else target.text
        for variant, value in variants.items():
            if value == before:
                raise ValueError(f"Variant {variant} leaves {path} unchanged")
            try:
                if attribute:
                    target.set(attribute, value)
                else:
                    target.text = value
                derived = etree.tostring(tree, encoding="UTF-8")
            finally:
                if attribute:
                    target.set(attribute, before)
                else:
                    target.text = before
            cases.append({
                "source_id": pair["source_id"],
                "constraint_key": pair["constraint_key"],
                "occurrence_key": occurrence_key,
                "namespaces": dict(namespaces),
                "path": path,
                "variant": variant,
                "derived_xml": derived,
            })
    return cases


def _reviewed_value(spec, variant, current):
    """Return the planned XML value and whether the reviewed rule should fire."""
    condition = spec["condition"]
    if condition == "allowed values":
        allowed = spec["allowed_values"]
        if not isinstance(allowed, (list, tuple)) or not allowed:
            raise ValueError("Missing reviewed allowed values")
        if variant == "allowed value":
            return next((v for v in allowed if v != current), allowed[0]), False
        if variant == "disallowed value":
            value = spec["disallowed_value"]
            if value is None or value in allowed:
                raise ValueError("Reviewed disallowed value is missing or listed as allowed")
            return value, True
    elif condition == "required data" and variant == "remove the required data point":
        return None, True
    elif condition in {"inclusive minimum", "inclusive maximum", "exclusive minimum", "exclusive maximum"}:
        mode, boundary = condition.split()
        limit = Decimal(str(spec[boundary]))
        if not limit.is_finite():
            raise ValueError("Expected a finite boundary")
        if variant == f"exactly the {boundary}":
            return format(limit, "f"), mode == "exclusive"
        direction = "below" if boundary == "minimum" else "above"
        if variant == f"one permitted step {direction}":
            step = Decimal(str(spec["step"]))
            if not step.is_finite() or step <= 0:
                raise ValueError("Expected a positive finite step")
            outside = limit - step if direction == "below" else limit + step
            return format(outside, "f"), True
    elif condition == "conditional requirement":
        if variant == "condition true and data present":
            value = current if current and current.strip() else spec["present_value"]
            if not value.strip():
                raise ValueError("Expected a nonblank present value")
            return value, False
        if variant in {"condition true and data missing", "condition false and data missing"}:
            return None, variant == "condition true and data missing"
    raise NotImplementedError(f"No generator for {condition!r} and {variant!r}")


def generate_specification_variant(*, original_xml, path, specification, variant):
    """Build one isolated case using reviewed inputs only, before host validation."""
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.parse(BytesIO(original_xml), parser)
    if tree.docinfo.doctype:
        raise ValueError("Document type declarations are unsupported")
    bindings = specification.get("namespaces") or _xpath_bindings(tree)

    def resolve(location):
        matches = tree.xpath(location, namespaces=bindings)
        if not isinstance(matches, list) or len(matches) != 1:
            raise ValueError(f"Expected one occurrence at {location}")
        match = matches[0]
        if getattr(match, "is_attribute", False):
            return match.getparent(), match.attrname
        if not isinstance(match, etree._Element) or not isinstance(match.tag, str) or len(match):
            raise ValueError(f"Expected a leaf element or attribute at {location}")
        return match, None

    def edit(node, attribute, value):
        if attribute:
            if value is None:
                del node.attrib[attribute]
            else:
                node.set(attribute, value)
        elif value is None:
            parent = node.getparent()
            if parent is None:
                raise ValueError("Cannot remove the document root")
            parent.remove(node)
        else:
            node.text = value

    target, attribute = resolve(path)
    current = target.get(attribute) if attribute else target.text
    value, violation = _reviewed_value(specification, variant, current)
    if specification["condition"] == "conditional requirement":
        flag, flag_attr = resolve(specification["condition_path"])
        if flag is target and (attribute is None or flag_attr == attribute):
            raise ValueError("Condition and target must be independently editable")
        key = "true_value" if variant.startswith("condition true ") else "false_value"
        edit(flag, flag_attr, specification[key])
    edit(target, attribute, value)

    finding = {k: specification[k] for k in ("constraint_key", "message_id", "severity")}
    finding["path"] = path
    return {
        "variant": variant,
        "path": path,
        "derived_xml": etree.tostring(tree, encoding="UTF-8"),
        "expected_findings": [finding] if violation else [],
    }


def _target_finding_counts(findings):
    """Count normalized occurrences without relying on report order."""
    from collections import Counter

    if not isinstance(findings, (list, tuple)):
        raise ValueError("Missing target finding list")
    counts = Counter()
    for finding in findings:
        if not isinstance(finding, Mapping):
            raise ValueError("Invalid target finding")
        key = tuple(finding.get(k) for k in ("constraint_key", "message_id", "severity", "path"))
        count = finding.get("count", 1)
        if not all(isinstance(v, str) and v.strip() for v in key):
            raise ValueError("Incomplete target finding identity")
        if type(count) is not int or count < 1:
            raise ValueError("Invalid target finding count")
        counts[key] += count
    return counts


def assess_variant_outcome(*, expected_findings, report):
    """Compare reviewed expectations with the findings after baseline reconciliation."""
    if not isinstance(report, Mapping) or report.get("data_validation_stage") != "COMPLETED":
        return {"status": "FAIL", "reason": "Data validation did not complete"}
    try:
        expected = _target_finding_counts(expected_findings)
        actual = _target_finding_counts(report.get("findings"))
    except ValueError as error:
        return {"status": "FAIL", "reason": str(error)}
    if actual != expected:
        return {"status": "FAIL", "reason": "Target findings differ from reviewed expectations"}
    if not expected and report.get("rejected"):
        return {"status": "FAIL", "reason": "Valid variant was rejected"}
    return {"status": "PASS"}


def plan_specification_cases(*, original_xml, requests):
    """Keep every applicable request, including cases that cannot yet run."""
    from collections import Counter
    from lxml import etree

    cases = []
    for request in requests:
        spec = request["specification"]
        case = {field: request[field] for field in ("source_id", "path", "variant")}
        case["constraint_key"] = spec["constraint_key"]
        try:
            for field in ("condition", "message_id", "severity"):
                if not isinstance(spec.get(field), str) or not spec[field].strip():
                    raise ValueError(f"Missing reviewed field: {field}")
            generated = generate_specification_variant(
                original_xml=original_xml, path=case["path"],
                specification=spec, variant=case["variant"],
            )
        except NotImplementedError as error:
            case.update(status="NOT IMPLEMENTED", reason=str(error))
        except KeyError as error:
            case.update(status="BLOCKED", reason=f"Missing reviewed field: {error}")
        except (ValueError, TypeError, InvalidOperation, etree.XPathError, etree.XMLSyntaxError) as error:
            case.update(status="BLOCKED", reason=str(error) or "Unresolved specification")
        else:
            case.update(generated, status="READY")
        cases.append(case)

    return {"cases": cases, "counts": dict(Counter(case["status"] for case in cases))}


def plan_synthetic_pair(*, original_xml, specification, parent_path, prerequisite_xml, target_path):
    """Build both cases from one reviewed prerequisite without changing source coverage."""
    from lxml import etree

    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    tree = etree.parse(BytesIO(original_xml), parser)
    if tree.docinfo.doctype:
        raise ValueError("Document type declarations are unsupported")
    bindings = dict(specification.get("namespaces") or _xpath_bindings(tree))

    def select(path):
        return tree.xpath(path, namespaces=bindings)

    original_count = len(select(target_path))
    if original_count:
        raise ValueError("Target already exists in the original XML")

    def no_cases(reason, status="BLOCKED"):
        return {"status": status, "reason": reason, "cases": [],
                "original_occurrence_count": original_count, "synthetic_case_count": 0}

    review = specification.get("reviewed_non_applicability")
    if isinstance(review, str) and review.strip():
        return no_cases(review, "NOT APPLICABLE")

    if specification.get("condition") != "conditional requirement":
        return no_cases(f"Missing reviewed conditional requirement for {target_path}")
    condition_path = specification.get("condition_path")
    if not condition_path or not specification.get("true_value"):
        return no_cases(f"Missing condition path or true value for {target_path}")
    container_path, _, name = target_path.rpartition("/")
    try:
        parents = select(parent_path)
        if len(parents) != 1 or not isinstance(parents[0], etree._Element):
            return no_cases(f"Expected one source parent at {parent_path}")
        if not prerequisite_xml:
            return no_cases(f"Missing prerequisite XML for {condition_path}")
        fragment = etree.parse(BytesIO(prerequisite_xml), parser)
        if fragment.docinfo.doctype:
            return no_cases(f"Unsupported document type in prerequisite for {condition_path}")
        context = fragment.getroot()
        parents[0].append(context)
        containers = select(container_path)
        if len(containers) != 1 or containers[0] not in set(context.iter()):
            return no_cases(f"Prerequisite must supply one target parent at {container_path}")
        if select(target_path):
            return no_cases(f"Prerequisite already contains {target_path}")
        flags = select(condition_path)
        flag = flags[0] if len(flags) == 1 else None
        if isinstance(flag, etree._Element):
            flag = flag.text
        if flag != specification["true_value"]:
            return no_cases(f"Prerequisite does not establish {condition_path}")
        value, _ = _reviewed_value(specification, "condition true and data present", None)
        if ":" in name:
            prefix, local = name.split(":", 1)
            name = etree.QName(bindings[prefix], local)
    except (etree.XMLSyntaxError, etree.XPathError, KeyError, ValueError) as error:
        return no_cases(f"Invalid prerequisite for {target_path}: {error}")

    edits = []
    for node in context.iter():
        if not isinstance(node.tag, str):
            continue
        path = _indexed_path(node, bindings)
        edits.append({"path": path, "before": None, "after": node.text})
        for attr, value in node.attrib.items():
            edits.append({"path": path + "/@" + _xpath_name(attr, bindings),
                          "before": None, "after": value})

    missing = etree.tostring(tree, encoding="UTF-8")
    child = etree.SubElement(containers[0], name)
    child.text = value
    if select(target_path) != [child]:
        return no_cases(f"Synthetic target does not match {target_path}")

    finding = {k: specification[k] for k in ("constraint_key", "message_id", "severity")}
    finding["path"] = target_path
    cases = []
    for variant in ("present", "missing"):
        present = variant == "present"
        cases.append({
            "synthetic": True, "variant": variant, "path": target_path,
            "constraint_key": specification["constraint_key"],
            "namespaces": dict(bindings),
            "derived_xml": etree.tostring(tree, encoding="UTF-8") if present else missing,
            "prerequisite_edits": [edit.copy() for edit in edits],
            "target_edits": [{"path": target_path, "before": None, "after": value}] if present else [],
            "expected_findings": [] if present else [finding],
        })
    return {"cases": cases, "original_occurrence_count": original_count,
            "synthetic_case_count": len(cases)}


QA = Namespace("https://dynamicontology.com/uad36/qa#")
_QA_CASE = {
    "case_id": QA.caseId, "agency": QA.agency, "source_digest": QA.sourceDigest,
    "constraint_key": QA.constraintKey, "spreadsheet_row": QA.spreadsheetRow,
    "xpath": QA.xpath, "occurrence_key": QA.occurrenceKey, "path": QA.path,
    "variant": QA.variant,
}
_QA_EXECUTION = {
    "run_id": QA.runId, "build": QA.build, "submission_id": QA.submissionId,
    "outcome": QA.outcome,
}
_QA_FINDING = {
    "constraint_key": QA.constraintKey, "message_id": QA.messageId,
    "severity": QA.severity, "path": QA.path,
}
_QA_LINKS = {"expected_findings": QA.expectedFinding, "observed_findings": QA.observedFinding}


def _qa_fields(record, fields):
    """Keep only scalar evidence. Never serialize the complete input objects."""
    result = {}
    for key in fields:
        value = record[key]
        if key == "spreadsheet_row":
            if type(value) is not int or value < 1:
                raise ValueError("Invalid spreadsheet row")
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"Invalid QA field: {key}")
        result[key] = value
    return result


def record_qa_execution(*, database, case, execution):
    """Atomically persist a reviewed case snapshot and its completed result."""
    if case["case_id"] != execution["case_id"]:
        raise ValueError("Execution belongs to a different case")
    evidence = {"case": _qa_fields(case, _QA_CASE), "execution": _qa_fields(execution, _QA_EXECUTION)}
    if "specification_digest" in execution:
        evidence["execution"].update(_qa_fields(execution, ("specification_digest",)))
    for role in _QA_LINKS:
        evidence[role] = [_qa_fields(item, _QA_FINDING) for item in execution[role]]
    snapshot = json.dumps(evidence, sort_keys=True)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("BEGIN IMMEDIATE")
        _ensure_qa_tables(db)
        key = (execution["run_id"], execution["submission_id"])
        db.execute("INSERT INTO qa_executions (run_id, submission_id, evidence) VALUES (?, ?, ?)",
                   (*key, snapshot))
        db.execute("INSERT INTO qa_publication_outbox (run_id, submission_id) VALUES (?, ?)", key)


def _ensure_qa_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS qa_executions (
            run_id TEXT NOT NULL, submission_id TEXT NOT NULL,
            evidence TEXT NOT NULL, PRIMARY KEY (run_id, submission_id)
        )
    """)
    # Only seed pre-outbox records on first creation, never after a successful drain.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qa_publication_outbox'").fetchone():
        db.execute("""
            CREATE TABLE qa_publication_outbox (
                run_id TEXT NOT NULL, submission_id TEXT NOT NULL,
                PRIMARY KEY (run_id, submission_id),
                FOREIGN KEY (run_id, submission_id) REFERENCES qa_executions(run_id, submission_id)
            )
        """)
        db.execute("INSERT INTO qa_publication_outbox SELECT run_id, submission_id FROM qa_executions")


def _qa_resource(kind, *identity):
    digest = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return QA[f"{kind}-{digest}"]


def project_qa_evidence(*, database):
    """Rebuild the QA graph solely from committed SQLite evidence."""
    uri = Path(database).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return _qa_graph(snapshot for (snapshot,) in db.execute("SELECT evidence FROM qa_executions"))


def _qa_graph(snapshots):
    graph = Graph()
    graph.bind("qa", QA)

    def describe(node, kind, record, fields):
        graph.add((node, RDF.type, kind))
        for key, predicate in fields.items():
            graph.add((node, predicate, Literal(record[key])))

    for snapshot in snapshots:
        evidence = json.loads(snapshot)
        case, execution = evidence["case"], evidence["execution"]
        case_node = _qa_resource("case", case)
        result = _qa_resource("execution", execution["run_id"], execution["submission_id"])
        describe(case_node, QA.TestCase, case, _QA_CASE)
        describe(result, QA.Execution, execution, _QA_EXECUTION)
        if "specification_digest" in execution:
            graph.add((result, QA.specificationDigest, Literal(execution["specification_digest"])))
        graph.add((result, QA.testCase, case_node))
        for role, predicate in _QA_LINKS.items():
            for index, finding in enumerate(evidence[role]):
                node = _qa_resource("finding", result, role, index)
                graph.add((result, predicate, node))
                describe(node, QA.Finding, finding, _QA_FINDING)
    return graph


def sync_qa_evidence(*, database, publish):
    """Publish pending triples by RDF set union. Retry with identical IRIs after lost acknowledgement."""
    with closing(sqlite3.connect(database)) as db:
        with db:
            db.execute("BEGIN IMMEDIATE")
            _ensure_qa_tables(db)
        pending = db.execute("""
            SELECT run_id, submission_id, evidence
            FROM qa_publication_outbox JOIN qa_executions USING (run_id, submission_id)
        """).fetchall()
        if not pending:
            return 0

        # No SQLite write lock during network I/O. A failed attempt leaves all keys pending.
        graph = _qa_graph(snapshot for _, _, snapshot in pending)
        try:
            if publish(graph) is False:
                return 0
        except OSError:
            return 0

        with db:
            db.executemany(
                "DELETE FROM qa_publication_outbox WHERE run_id = ? AND submission_id = ?",
                ((run, submission) for run, submission, _ in pending),
            )
        return len(pending)


def _coverage_evidence_report(*, matrix, cases, executions, reviewed, expected_pairs,
                              build, specification_digest):
    """Project reviewed QA evidence by planned case, independently of release approval.

    A retry is another execution trace, not another manifest case. Only
    evidence from this build and specification can determine its outcome.
    Keep synthetic contexts outside original-occurrence and original-case
    totals. Missing baseline or finding evidence remains missing.
    """
    from collections import Counter, defaultdict
    from copy import deepcopy

    def select(record, fields):
        return {field: deepcopy(record[field]) for field in fields if field in record}

    def findings(value, fields):
        if not isinstance(value, (list, tuple)) or not all(isinstance(f, Mapping) for f in value):
            return None
        return [select(f, fields) for f in value]

    def present(value):
        return isinstance(value, str) and bool(value.strip())

    def pair_key(record):
        return record["constraint_key"], record["source_id"]

    points = defaultdict(set)
    matrix_pair_counts = Counter(pair_key(row) for row in matrix)
    for row in matrix:
        points[pair_key(row)].update(path for path in (row.get("occurrences") or ()) if present(path))

    # Scope the evidence before grouping. A trace used for two different
    # cases is not authoritative evidence for either. Keep distinct retries
    # and collapse identical deliveries of the same trace.
    by_case = defaultdict(list)
    trace_cases = defaultdict(set)
    for execution in executions:
        trace = (execution.get("run_id"), execution.get("submission_id"))
        if (execution.get("build") != build
                or execution.get("specification_digest") != specification_digest
                or not all(map(present, trace))):
            continue
        key = execution["case_id"]
        trace_cases[trace].add(key)
        item = select(execution, (*_QA_EXECUTION, "case_id", "specification_digest"))
        for role in _QA_LINKS:
            if role in execution:
                item[role] = findings(execution[role], _QA_FINDING)
        # Deduplicate only the same logical delivery, not different attempts.
        if item not in by_case[key]:
            by_case[key].append(item)

    original_cases = defaultdict(list)
    synthetic_cases = []
    counts = Counter()
    duplicate_ids = Counter(case["case_id"] for case in cases)
    seen_cases = set()
    for case in cases:
        key = case["case_id"]
        if key in seen_cases:
            continue
        seen_cases.add(key)
        pair = pair_key(case)
        item = select(case, (*_QA_CASE, "source_id", "worksheet", "status", "reason",
                             "xml_path", "xml_digest", "synthetic", "namespaces"))
        if "expected_findings" in case:
            item["expected_findings"] = findings(case["expected_findings"], _QA_FINDING)
        for field in ("prerequisite_edits", "target_edits"):
            if field in case:
                item[field] = findings(case[field], ("path", "before", "after"))

        evidence = by_case[key]
        item["executions"] = evidence
        trace_counts = Counter((e["run_id"], e["submission_id"]) for e in evidence)
        ambiguous = any(count > 1 or len(trace_cases[trace]) > 1
                        for trace, count in trace_counts.items())
        observed = {e.get("outcome") for e in evidence}
        synthetic = case.get("synthetic") is True
        point = case.get("path", case.get("occurrence_key"))

        if key in reviewed:
            outcome = "EXCLUDED"
            item["exclusion"] = deepcopy(reviewed[key])
        elif (duplicate_ids[key] > 1 or pair not in expected_pairs
              or (not synthetic and point not in points[pair])):
            outcome = "BLOCKED"
            item.setdefault("reason", "Case does not have a unique reviewed manifest occurrence")
        elif case.get("status") in ("BLOCKED", "NOT IMPLEMENTED"):
            outcome = case["status"]
        elif ambiguous:
            outcome = "BLOCKED"
            item.setdefault("reason", "Conflicting or reused execution identity")
        elif "FAIL" in observed:
            # A passing retry cannot erase a recorded constraint mismatch.
            outcome = "FAIL"
        elif observed == {"PASS"}:
            outcome = "PASS"
        elif evidence:
            outcome = "BLOCKED"
        else:
            outcome = "PENDING"
        item["outcome"] = outcome
        if synthetic:
            synthetic_cases.append(item)
        else:
            original_cases[pair].append(item)
            counts[outcome] += 1

    rows = []
    pair_counts = Counter()
    seen_pairs = set()
    for row in matrix:
        pair = pair_key(row)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        item = select(row, ("constraint_key", "source_id", "source_digest", "agency",
                            "namespaces", "occurrences", "reason"))
        baseline = row.get("baseline")
        item["baseline"] = None
        if isinstance(baseline, Mapping):
            item["baseline"] = select(baseline, ("build", "status", "reason"))
            if "findings" in baseline:
                item["baseline"]["findings"] = findings(
                    baseline["findings"], ("finding_id", "severity", "data_location", "count"))
        variants = original_cases[pair]
        item["cases"] = variants
        item["occurrences"] = list(row.get("occurrences") or ())
        if "source_digest" not in item:
            digests = {case.get("source_digest") for case in variants
                       if present(case.get("source_digest"))}
            if len(digests) == 1:
                item["source_digest"] = digests.pop()

        applicability = row["status"]
        item["applicability"] = applicability
        outcomes = {case["outcome"] for case in variants}
        covered = {case.get("path", case.get("occurrence_key")) for case in variants}
        if pair not in expected_pairs or matrix_pair_counts[pair] > 1:
            status = "BLOCKED"
            item.setdefault("reason", "Unexpected or duplicate constraint/source pair")
        elif (applicability == "NOT APPLICABLE" and present(row.get("reason"))
              and not points[pair] and not variants):
            status = "NOT APPLICABLE"
        elif applicability == "NOT IMPLEMENTED":
            status = "NOT IMPLEMENTED"
        elif applicability != "APPLICABLE":
            status = "BLOCKED"
        elif "FAIL" in outcomes:
            status = "FAIL"
        elif (not points[pair] or points[pair] - covered
              or outcomes.intersection(("BLOCKED", "PENDING"))):
            status = "BLOCKED"
        elif "NOT IMPLEMENTED" in outcomes:
            status = "NOT IMPLEMENTED"
        elif "PASS" in outcomes and outcomes <= {"PASS", "EXCLUDED"}:
            status = "PASS"
        else:
            status = "BLOCKED"
        item["status"] = status
        rows.append(item)
        pair_counts[status] += 1

    # Missing rows remain visible as gaps, including any orphaned manifest
    # cases, so the detailed report never silently loses planned work.
    for pair in sorted((expected_pairs | original_cases.keys()) - seen_pairs):
        rows.append({
            "constraint_key": pair[0], "source_id": pair[1],
            "status": "BLOCKED", "reason": "Missing reviewed constraint/source pair",
            "occurrences": [], "baseline": None, "cases": original_cases[pair],
        })
        pair_counts["BLOCKED"] += 1

    return {
        "matrix": rows,
        "pair_counts": dict(pair_counts),
        "case_counts": dict(counts),
        "synthetic_cases": synthetic_cases,
        "original_occurrence_count": sum(len(paths) for paths in points.values()),
        "manifest_case_count": len(seen_cases),
    }


def evaluate_coverage_gate(*, constraint_keys, source_ids, matrix, cases, executions,
                           exclusions, build, specification_digest):
    """Evaluate one candidate and expose the evidence behind its coverage."""
    from itertools import product

    # Both the existing approval gate and the reviewer view consume these
    # inputs. Materialize once so iterable callers get the same evidence.
    matrix, cases, executions = tuple(matrix), tuple(cases), tuple(executions)
    issues = []

    def present(value):
        return isinstance(value, str) and bool(value.strip())

    if not present(build) or not present(specification_digest):
        issues.append("Missing build or specification digest")
    expected_pairs = set(product(constraint_keys, source_ids))
    seen_pairs = set()
    occurrences = set()
    for row in matrix:
        pair = (row["constraint_key"], row["source_id"])
        if pair not in expected_pairs or pair in seen_pairs or not all(map(present, pair)):
            issues.append(f"Unexpected or duplicate pair: {pair}")
        seen_pairs.add(pair)
        if row["status"] == "NOT APPLICABLE" and present(row.get("reason")) and not row.get("occurrences"):
            continue
        if row["status"] != "APPLICABLE" or not row.get("occurrences"):
            issues.append(f"Unresolved pair: {pair}")
            continue
        for point in row["occurrences"]:
            if not present(point) or (pair, point) in occurrences:
                issues.append(f"Invalid occurrence: {pair} {point}")
            occurrences.add((pair, point))
    for pair in sorted(expected_pairs - seen_pairs):
        issues.append(f"Missing pair: {pair}")

    planned = set()
    covered = set()
    for case in cases:
        key = case["case_id"]
        pair = (case["constraint_key"], case["source_id"])
        occurrence = case.get("occurrence_key")
        point = case.get("path", occurrence)
        if not all(map(present, (key, occurrence, case.get("variant")))) or key in planned:
            issues.append(f"Invalid or duplicate case: {key}")
        planned.add(key)
        if (pair, point) not in occurrences:
            issues.append(f"Unmatched occurrence for case: {key}")
        else:
            covered.add((pair, point))
    for pair, point in sorted(occurrences - covered):
        issues.append(f"Missing occurrence: {pair} {point}")

    reviewed = {}
    for item in exclusions:
        key = item.get("scope")
        try:
            date.fromisoformat(item.get("approval_date", ""))
        except (TypeError, ValueError):
            issues.append(f"Invalid approval date: {key}")
            continue
        if (key not in planned or key in reviewed or not present(item.get("approver"))
                or not present(item.get("rationale"))):
            issues.append(f"Unapproved or duplicate exclusion: {key}")
            continue
        reviewed[key] = dict(item)

    required = planned - reviewed.keys()
    passed = set()
    traces = set()
    for execution in executions:
        key = execution["case_id"]
        if key in reviewed:
            continue
        trace = (execution.get("run_id"), execution.get("submission_id"))
        if (key not in required or key in passed or not all(map(present, trace))
                or trace in traces or execution.get("build") != build
                or execution.get("specification_digest") != specification_digest
                or execution.get("outcome") != "PASS"):
            issues.append(f"Invalid passing evidence: {key}")
            continue
        traces.add(trace)
        passed.add(key)
    if not required:
        issues.append("No executable coverage")
        if reviewed:
            issues.extend(f"Excluded case: {key}" for key in sorted(reviewed))
        else:
            issues.extend(f"No executable case for pair: {pair}" for pair in sorted(expected_pairs))
    for key in sorted(required - passed):
        issues.append(f"Missing required pass: {key}")

    return {
        "status": "BLOCKED" if issues else "PASS",
        "issues": issues,
        "pair_count": len(seen_pairs),
        "required_count": len(required),
        "passed_count": len(passed),
        "coverage_percent": 100 * len(passed) / len(required) if required else 0,
        "excluded_count": len(reviewed),
        "exclusions": list(reviewed.values()),
        **_coverage_evidence_report(
            matrix=matrix, cases=cases, executions=executions, reviewed=reviewed,
            expected_pairs=expected_pairs, build=build,
            specification_digest=specification_digest,
        ),
    }


def _suite_digest(value):
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(canonical.encode("utf-8")).hexdigest()


def _suite_revision_changes(previous, current):
    """Compare governed inputs rather than revision-specific case identifiers."""
    old, new = previous["inputs"], current["inputs"]
    if _suite_digest(old) != previous["revision"]:
        raise ValueError("Previous manifest inputs do not match their revision")
    old_rules, new_rules = old["rule_digests"], new["rule_digests"]
    changed_rules = {key for key in old_rules.keys() | new_rules.keys()
                     if old_rules.get(key) != new_rules.get(key)}
    old_sources = {item["source_id"]: item for item in old["sources"]}
    new_sources = {item["source_id"]: item for item in new["sources"]}
    changed_sources = {key for key in old_sources.keys() | new_sources.keys()
                       if old_sources.get(key) != new_sources.get(key)}
    global_change = any(old[key] != new[key] for key in ("generator_version", "settings"))

    def affected(manifest):
        return sorted(case["case_id"] for case in manifest["cases"]
                      if global_change or case["constraint_key"] in changed_rules
                      or case["source_id"] in changed_sources)

    return {
        "previous_revision": previous["revision"],
        "previous_workbook_digest": old["workbook_digest"],
        "changed_rule_keys": sorted(changed_rules),
        "changed_source_ids": sorted(changed_sources.intersection(new_sources)),
        "retired_source_ids": sorted(old_sources.keys() - new_sources.keys()),
        "affected_case_ids": affected(current),
        "previous_affected_case_ids": affected(previous),
    }


def generate_deployment_suite(*, root, output_dir, workbook_path, inventory,
                              approved_rules, generator_version, settings, previous_manifest=None):
    """Build a deterministic manifest and publish only a complete, new directory."""
    from tempfile import TemporaryDirectory

    output = Path(output_dir)
    if output.exists():
        raise FileExistsError(output)
    sources = sorted(inventory, key=lambda item: item["source_id"])
    rules = {rule["constraint_key"]: rule for rule in approved_rules}
    if not rules or len(rules) != len(approved_rules):
        raise ValueError("Expected distinct approved constraint keys")
    if not sources or not settings["variants"]:
        raise ValueError("Sources and generation variants are required")

    inputs = {
        "workbook_digest": sha256(Path(workbook_path).read_bytes()).hexdigest(),
        "generator_version": generator_version,
        "settings": settings,
        "rule_digests": {key: _suite_digest(rule) for key, rule in rules.items()},
        "sources": [{k: source[k] for k in ("source_id", "agency", "relative_path", "version", "digest")}
                    for source in sources],
    }
    revision = _suite_digest(inputs)
    matrix = plan_applicability(
        root=root, inventory=sources, constraints={k: rules[k]["xpath"] for k in sorted(rules)},
        reviewed_non_applicability={},
    )
    cases = []
    manifest = {"revision": revision, "inputs": inputs, "matrix": matrix, "cases": cases}
    by_id = {source["source_id"]: source for source in sources}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        suite = Path(staging) / "suite"
        suite.mkdir()
        current_source = None
        for pair in matrix:
            if pair["status"] != "APPLICABLE":
                continue
            source_id = pair["source_id"]
            source = by_id[source_id]
            if current_source != source_id:
                xml = (Path(root) / source["agency"] / source["relative_path"]).read_bytes()
                if sha256(xml).hexdigest() != source["digest"]:
                    raise ValueError("Source XML changed during generation")
                current_source = source_id
            key = pair["constraint_key"]
            rule = rules[key]
            spec = {**rule, "namespaces": pair["namespaces"]}
            for path in pair["occurrences"]:
                occurrence = sha256("\0".join((source_id, key, path)).encode()).hexdigest()
                requests = [
                    {"source_id": source_id, "specification": spec, "path": path, "variant": variant}
                    for variant in rule.get("variants", settings["variants"])
                ]
                for case in plan_specification_cases(original_xml=xml, requests=requests)["cases"]:
                    case_id = _suite_digest([revision, occurrence, case["variant"]])
                    case.update(case_id=case_id, occurrence_key=occurrence, agency=source["agency"],
                                source_digest=source["digest"], worksheet=rule["worksheet"],
                                spreadsheet_row=rule["spreadsheet_row"], xpath=rule["xpath"])
                    if case["status"] == "READY":
                        data = case.pop("derived_xml")
                        case.update(xml_path=f"{case_id}.xml", xml_digest=sha256(data).hexdigest())
                        with (suite / case["xml_path"]).open("xb") as artifact:
                            artifact.write(data)
                    cases.append(case)
        if previous_manifest is not None:
            manifest.update(_suite_revision_changes(previous_manifest, manifest))
        encoded = json.dumps(manifest, sort_keys=True, indent=2, allow_nan=False)
        (suite / "manifest.json").write_bytes(encoded.encode("utf-8"))
        suite.rename(output)
    return manifest
