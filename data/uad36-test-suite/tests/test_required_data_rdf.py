"""Run RDF-defined required-data acceptance tests.

Current collection:
    55 unconditional tests
    30 conditional cases
     6 context-isolation cases
    --------------------------
    91 tests

RDF supplies test inputs and expectations, never production rules.
All XML variations are created in memory.

Schema gate (IT-77): data constraints run only after the submitted XML
passes the governed XML Schema. Every case therefore states which
data-validation stage it expects. The default is COMPLETED, so a case
cannot pass merely because the schema gate blocked data validation.
A case may declare t:expectedDataValidationStage "NOT_RUN_SCHEMA_GATE"
when its constructed value is invalid for the element's XML Schema type
(for example an empty xs:boolean); such a case expects no data findings.
"""

from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

import pytest
from rdflib import Graph, Literal, Namespace, RDF, URIRef

from app.models.enums import Investor, RuleType, Severity
from app.models.validation import ValidationRequest
from app.services.validation import ValidationService
from app.services.xml_schema_validator import UAD36_SCHEMA_PATH


T = Namespace("https://dynamicontology.com/uad36/test-vocabulary#")
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "required_data"
DEFINITION_FILES = (
    FIXTURES / "test-suite.ttl",
    FIXTURES / "sales-contract-tests.ttl",
    FIXTURES / "context-isolation-tests.ttl",
)
TYPE_PAIRS = {
    T.TestSuite: T.TestCase,
    T.ConditionalTestSuite: T.ConditionalTestCase,
    T.ContextIsolationSuite: T.ContextIsolationCase,
}
XSI = "http://www.w3.org/2001/XMLSchema-instance"
NIL_ATTRIBUTE = f"{{{XSI}}}nil"
TARGET_STATES = {T.Absent, T.Present, T.Empty, T.Whitespace, T.Nil}
STAGE_COMPLETED = "COMPLETED"
STAGE_SCHEMA_GATE = "NOT_RUN_SCHEMA_GATE"
DATA_VALIDATION_STAGES = {STAGE_COMPLETED, STAGE_SCHEMA_GATE}


def one(graph, subject, predicate):
    values = list(graph.objects(subject, predicate))
    if len(values) != 1:
        raise ValueError(
            f"{subject}: expected one {predicate}, found {len(values)}"
        )
    return values[0]


def string_value(graph, subject, predicate, allow_blank=False):
    value = one(graph, subject, predicate)
    if not isinstance(value, Literal) or not isinstance(
        value.toPython(), str
    ):
        raise ValueError(f"{subject}: {predicate} must be a string literal")
    text = str(value)
    if not allow_blank and not text.strip():
        raise ValueError(f"{subject}: {predicate} must not be blank")
    return text


def count_value(graph, subject, predicate):
    value = one(graph, subject, predicate)
    number = value.toPython() if isinstance(value, Literal) else None
    if type(number) is not int or number < 0:
        raise ValueError(
            f"{subject}: {predicate} must be a nonnegative integer"
        )
    return number


def boolean_value(graph, subject, predicate):
    value = one(graph, subject, predicate)
    result = value.toPython() if isinstance(value, Literal) else None
    if type(result) is not bool:
        raise ValueError(f"{subject}: {predicate} must be a boolean")
    return result


def fixture_path(relative):
    portable = PurePosixPath(relative)
    if (
        portable.is_absolute()
        or ".." in portable.parts
        or "\\" in relative
        or ":" in relative
    ):
        raise ValueError(f"Invalid relative fixture path: {relative}")
    path = FIXTURES.joinpath(*portable.parts).resolve()
    if not path.is_relative_to(FIXTURES.resolve()):
        raise ValueError(f"Fixture path escapes fixture directory: {relative}")
    if not path.is_file():
        raise ValueError(f"Fixture does not exist: {path}")
    return path


def namespaces(graph, subject):
    result = {}
    for binding in graph.objects(subject, T.namespaceBinding):
        prefix = string_value(graph, binding, T.prefix)
        iri = one(graph, binding, T.namespaceIRI)
        if not isinstance(iri, URIRef):
            raise ValueError("namespaceIRI must be an IRI")
        if prefix in result:
            raise ValueError(f"Duplicate namespace prefix: {prefix}")
        result[prefix] = str(iri)
    if not result:
        raise ValueError(f"{subject}: XML namespace bindings are required")
    return result


def suite_subjects(graph, suite_type):
    subjects = sorted(set(graph.subjects(RDF.type, suite_type)), key=str)
    if not subjects:
        raise ValueError(f"No suites declared for {suite_type}")
    for subject in subjects:
        if not isinstance(subject, URIRef):
            raise ValueError("Every suite must have a stable IRI")
        if string_value(graph, subject, T.definitionVersion) != "1":
            raise ValueError(f"{subject}: unsupported definition version")
    return subjects


def validate_memberships(graph):
    suite_types = {}
    for suite_type in TYPE_PAIRS:
        for subject in graph.subjects(RDF.type, suite_type):
            if subject in suite_types:
                raise ValueError(f"{subject}: conflicting suite types")
            suite_types[subject] = suite_type

    case_types = {}
    for case_type in TYPE_PAIRS.values():
        for member in graph.subjects(RDF.type, case_type):
            if member in case_types:
                raise ValueError(f"{member}: conflicting case types")
            case_types[member] = case_type

    if set(graph.subjects(T.inSuite, None)) != set(case_types):
        raise ValueError(
            "Every case must have membership and a supported case type"
        )

    for member, case_type in case_types.items():
        if not isinstance(member, URIRef):
            raise ValueError("Every case must have a stable IRI")
        owner = one(graph, member, T.inSuite)
        suite_type = suite_types.get(owner)
        if suite_type is None:
            raise ValueError(f"{member}: unknown suite {owner}")
        if TYPE_PAIRS[suite_type] != case_type:
            raise ValueError(f"{member}: case type does not match its suite")


def members(graph, subject, case_type):
    found = set(graph.subjects(T.inSuite, subject))
    expected = count_value(graph, subject, T.expectedCaseCount)
    if expected == 0 or len(found) != expected:
        raise ValueError(
            f"{subject}: expected {expected} cases, found {len(found)}"
        )
    for member in found:
        if (member, RDF.type, case_type) not in graph:
            raise ValueError(f"{member}: expected type {case_type}")
        if one(graph, member, T.inSuite) != subject:
            raise ValueError(f"{member}: invalid suite membership")
    return sorted(found, key=str)


def fatal_severity(graph, subject):
    severity = string_value(graph, subject, T.expectedSeverity)
    if severity != Severity.FATAL.value:
        raise ValueError(f"{subject}: expected Fatal severity")
    return severity


def expanded_name(qname, ns):
    parts = qname.split(":")
    if len(parts) != 2 or not all(parts):
        raise ValueError(f"Expected a qualified element name: {qname}")
    prefix, local = parts
    if prefix not in ns or any(c in local for c in "/[]@* \t\n"):
        raise ValueError(f"Invalid qualified element name: {qname}")
    return f"{{{ns[prefix]}}}{local}"


def load_definitions():
    graph = Graph()
    seen_suites = set()
    seen_cases = set()

    for path in DEFINITION_FILES:
        if not path.is_file():
            raise ValueError(f"Missing RDF definitions: {path}")
        document = Graph()
        document.parse(path, format="turtle")

        document_suites = {
            subject
            for kind in TYPE_PAIRS
            for subject in document.subjects(RDF.type, kind)
        }
        document_cases = {
            subject
            for kind in TYPE_PAIRS.values()
            for subject in document.subjects(RDF.type, kind)
        }
        if not document_suites:
            raise ValueError(f"No supported suites declared in {path}")
        if seen_suites & document_suites:
            raise ValueError(f"Duplicate suite definitions across files: {path}")
        if seen_cases & document_cases:
            raise ValueError(f"Duplicate case definitions across files: {path}")

        seen_suites.update(document_suites)
        seen_cases.update(document_cases)
        graph += document

    validate_memberships(graph)
    return graph


def load_required_suite(graph):
    subjects = suite_subjects(graph, T.TestSuite)
    if len(subjects) != 1:
        raise ValueError("Expected exactly one unconditional suite")
    subject = subjects[0]

    if one(graph, subject, T.findingScope) != T.DeclaredRuleIds:
        raise ValueError("Unsupported required-data finding scope")
    if one(graph, subject, T.caseKind) != T.MissingElement:
        raise ValueError("Expected MissingElement cases")
    if count_value(graph, subject, T.expectedCaseCount) != 53:
        raise ValueError("The original suite must contain 53 cases")

    suite = {
        "baseline": fixture_path(
            string_value(graph, subject, T.baselinePath)
        ),
        "namespaces": namespaces(graph, subject),
        "severity": fatal_severity(graph, subject),
        "baseline_count": count_value(
            graph, subject, T.expectedBaselineFindingCount
        ),
        "matching_count": count_value(
            graph, subject, T.expectedMatchingFindingCount
        ),
        "other_count": count_value(
            graph, subject, T.expectedOtherScopedFindingCount
        ),
    }
    if (
        suite["baseline_count"],
        suite["matching_count"],
        suite["other_count"],
    ) != (0, 1, 0):
        raise ValueError("Required-data count contract must be 0, 1, 0")

    cases = []
    for member in members(graph, subject, T.TestCase):
        case = {
            "fixture": fixture_path(
                string_value(graph, member, T.fixturePath)
            ),
            "row_id": string_value(graph, member, T.rowId),
            "element": string_value(graph, member, T.primaryDataElement),
            "rule_id": string_value(graph, member, T.ruleId),
            "xml_context": string_value(graph, member, T.xmlContext),
        }
        case["id"] = f"{case['row_id']}-{case['rule_id']}"
        cases.append(case)

    for field in ("row_id", "rule_id", "fixture"):
        values = [case[field] for case in cases]
        if len(set(values)) != len(values):
            raise ValueError(f"Duplicate required-data case {field}")

    suite["cases"] = sorted(cases, key=lambda case: case["id"])
    suite["rule_ids"] = {case["rule_id"] for case in cases}
    return suite


def load_condition_context(graph, subject):
    if one(graph, subject, T.conditionOperator) != T.Equals:
        raise ValueError(f"{subject}: only Equals conditions are supported")

    suite = {
        "iri": str(subject),
        "baseline": fixture_path(
            string_value(graph, subject, T.baselinePath)
        ),
        "namespaces": namespaces(graph, subject),
        "row_id": string_value(graph, subject, T.rowId),
        "rule_id": string_value(graph, subject, T.ruleId),
        "element": string_value(graph, subject, T.primaryDataElement),
        "severity": fatal_severity(graph, subject),
        "context": string_value(graph, subject, T.contextPath),
        "context_count": count_value(
            graph, subject, T.expectedContextCount
        ),
        "trigger": string_value(graph, subject, T.triggerElement),
        "target": string_value(graph, subject, T.targetElement),
        "xml_context": string_value(graph, subject, T.xmlContext),
        "condition_value": string_value(graph, subject, T.conditionValue),
    }
    if suite["context_count"] != 1:
        raise ValueError("This runner requires one primary context")
    suite["trigger_tag"] = expanded_name(
        suite["trigger"], suite["namespaces"]
    )
    suite["target_tag"] = expanded_name(
        suite["target"], suite["namespaces"]
    )
    if suite["trigger_tag"] == suite["target_tag"]:
        raise ValueError("Trigger and target must be different")
    if suite["target_tag"].rsplit("}", 1)[-1] != suite["element"]:
        raise ValueError("Target and Primary Data Element disagree")
    if suite["xml_context"] != suite["context"] + "/" + suite["target"]:
        raise ValueError("Finding context does not identify the target")
    return suite


def load_case_core(graph, member, suite):
    state = one(graph, member, T.targetState)
    if state not in TARGET_STATES:
        raise ValueError(f"{member}: unsupported targetState {state}")
    stages = list(graph.objects(member, T.expectedDataValidationStage))
    if len(stages) > 1:
        raise ValueError(f"{member}: expected at most one data stage")
    stage = (
        string_value(graph, member, T.expectedDataValidationStage)
        if stages
        else STAGE_COMPLETED
    )
    if stage not in DATA_VALIDATION_STAGES:
        raise ValueError(f"{member}: unsupported data stage {stage}")
    if stage == STAGE_SCHEMA_GATE and state not in {T.Empty, T.Whitespace}:
        raise ValueError(
            f"{member}: only Empty or Whitespace targets may expect "
            "the schema gate"
        )
    case = {
        "id": str(member).rsplit("/", 1)[-1],
        "trigger_value": string_value(graph, member, T.triggerValue),
        "condition_result": boolean_value(
            graph, member, T.expectedConditionResult
        ),
        "state": state,
        "matching_count": count_value(
            graph, member, T.expectedMatchingFindingCount
        ),
        "stage": stage,
    }
    condition = case["trigger_value"] == suite["condition_value"]
    if condition != case["condition_result"]:
        raise ValueError(f"{member}: inconsistent condition expectation")
    expected_count = (
        0
        if stage == STAGE_SCHEMA_GATE
        else int(condition and state != T.Present)
    )
    if case["matching_count"] != expected_count:
        raise ValueError(f"{member}: inconsistent finding expectation")
    return case


def load_conditional_suite(graph, subject):
    suite = load_condition_context(graph, subject)
    if suite["namespaces"].get("xsi") != XSI:
        raise ValueError("Expected the XML Schema Instance namespace")

    cases = []
    for member in members(graph, subject, T.ConditionalTestCase):
        case = load_case_core(graph, member, suite)
        case["scenario"] = string_value(graph, member, T.scenarioId)
        case["target_value"] = None

        values = list(graph.objects(member, T.targetValue))
        if case["state"] in {T.Present, T.Whitespace}:
            value = string_value(
                graph, member, T.targetValue, allow_blank=True
            )
            if case["state"] == T.Present and not value.strip():
                raise ValueError(f"{member}: Present requires nonblank text")
            if case["state"] == T.Whitespace and (
                not value or value.strip()
            ):
                raise ValueError(f"{member}: expected whitespace-only text")
            case["target_value"] = value
        elif values:
            raise ValueError(f"{member}: targetValue is not allowed here")
        cases.append(case)

    suite["cases"] = sorted(cases, key=lambda case: case["id"])
    return suite


def load_isolation_suite(graph, subject):
    suite = load_condition_context(graph, subject)
    suite.update({
        "scenario": string_value(graph, subject, T.scenarioId),
        "distractor_context": string_value(
            graph, subject, T.distractorContextPath
        ),
        "distractor_count": count_value(
            graph, subject, T.expectedDistractorContextCount
        ),
        "supplied_value": string_value(
            graph, subject, T.suppliedTargetValue
        ),
        "repeat_count": count_value(
            graph, subject, T.repeatValidationCount
        ),
    })
    if suite["distractor_count"] != 1:
        raise ValueError("Isolation requires exactly one distractor context")
    if suite["context"] == suite["distractor_context"]:
        raise ValueError("Primary and distractor paths must differ")
    if suite["repeat_count"] < 2:
        raise ValueError("Isolation requires at least two validation runs")

    cases = []
    for member in members(graph, subject, T.ContextIsolationCase):
        case = load_case_core(graph, member, suite)
        case["scenario"] = suite["scenario"]
        case["target_value"] = suite["supplied_value"]
        case["distractor_trigger"] = string_value(
            graph, member, T.distractorTriggerValue
        )
        case["distractor_state"] = one(
            graph, member, T.distractorTargetState
        )
        if case["state"] not in {T.Absent, T.Present}:
            raise ValueError("Isolation supports Absent and Present only")
        if case["distractor_state"] not in {T.Absent, T.Present}:
            raise ValueError("Unsupported distractor target state")
        cases.append(case)

    suite["cases"] = sorted(cases, key=lambda case: case["id"])
    return suite


def parameters(suites):
    pairs = [
        (suite, case)
        for suite in suites
        for case in suite["cases"]
    ]
    ids = [case["id"] for _, case in pairs]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate test IDs across suites")
    return pairs, ids


GRAPH = load_definitions()
REQUIRED = load_required_suite(GRAPH)
CONDITIONAL_SUITES = [
    load_conditional_suite(GRAPH, subject)
    for subject in suite_subjects(GRAPH, T.ConditionalTestSuite)
]
ISOLATION_SUITES = [
    load_isolation_suite(GRAPH, subject)
    for subject in suite_subjects(GRAPH, T.ContextIsolationSuite)
]
CONDITIONAL_CASES, CONDITIONAL_IDS = parameters(CONDITIONAL_SUITES)
ISOLATION_CASES, ISOLATION_IDS = parameters(ISOLATION_SUITES)


def select_nodes(root, path, ns):
    if not path.startswith("//"):
        raise ValueError(f"Unsupported XML context: {path}")
    wrapper = ET.Element("_test_document")
    wrapper.append(root)
    try:
        return wrapper.findall("." + path, namespaces=ns)
    except (SyntaxError, KeyError) as error:
        raise ValueError(f"Invalid XML context {path}: {error}") from error


def schema_messages(result):
    assessment = result.schema_assessment
    if assessment is None:
        return ["no schema assessment recorded"]
    return [finding.message for finding in assessment.findings]


def validate_xml(
    xml_text, package_name, service=None, expected_stage=STAGE_COMPLETED
):
    if service is None:
        service = ValidationService()
    result = service.validate(
        ValidationRequest(
            package_name=package_name,
            xml_text=xml_text,
            investor_scope=Investor.BOTH,
        )
    )
    # IT-77: a data expectation is meaningful only if the stage matches.
    # Without this check, a case expecting zero findings would pass
    # whenever the schema gate blocked data validation.
    assert result.data_validation_stage == expected_stage, (
        f"{package_name}: expected data-validation stage {expected_stage}, "
        f"received {result.data_validation_stage}; "
        f"schema findings: {schema_messages(result)[:3]}"
    )
    if expected_stage == STAGE_SCHEMA_GATE:
        assert result.schema_assessment is not None, (
            f"{package_name}: schema assessment must be recorded"
        )
        assert result.schema_assessment.well_formed, (
            f"{package_name}: the constructed XML must be well formed"
        )
        assert not result.schema_assessment.schema_valid, (
            f"{package_name}: expected a schema rejection"
        )
        assert result.schema_assessment.findings, (
            f"{package_name}: a schema rejection must report findings"
        )
        assert not result.passed, (
            f"{package_name}: a schema rejection must not pass"
        )
        assert not result.findings, (
            f"{package_name}: no data findings may be produced when the "
            f"schema gate blocks data validation: {describe(result.findings)}"
        )
        return result
    schema_failures = [
        finding
        for finding in result.findings
        if finding.rule_type == RuleType.SCHEMA
        and finding.severity
        in {Severity.ERROR, Severity.CRITICAL, Severity.FATAL}
    ]
    assert not schema_failures, (
        f"{package_name}: XML processing failed: "
        f"{[finding.finding for finding in schema_failures]}"
    )
    return result


def validate_file(path):
    return validate_xml(path.read_text(encoding="utf-8-sig"), path.name)


def describe(findings):
    return [
        {
            "rule_id": finding.rule_id,
            "row_id": finding.row_id,
            "severity": str(finding.severity),
            "xml_context": finding.data_location,
        }
        for finding in findings
    ]


def check_finding(finding, row_id, severity, xml_context, test_id):
    assert finding.row_id == row_id, (
        f"{test_id}: expected row {row_id}, received {finding.row_id}"
    )
    assert str(finding.severity) == severity, (
        f"{test_id}: expected {severity}, received {finding.severity}"
    )
    assert finding.data_location == xml_context, (
        f"{test_id}: incorrect XML context\n"
        f"Expected: {xml_context}\n"
        f"Received: {finding.data_location}"
    )


def check_conditional_result(result, suite, case):
    matching = [
        finding for finding in result.findings
        if finding.rule_id == suite["rule_id"]
    ]
    assert len(matching) == case["matching_count"], (
        f"{case['id']} ({case['scenario']}): expected "
        f"{case['matching_count']} findings for {suite['rule_id']}; "
        f"received {describe(result.findings)}"
    )
    for finding in matching:
        check_finding(
            finding, suite["row_id"], suite["severity"],
            suite["xml_context"], case["id"],
        )
        assert finding.primary_data_element == suite["element"], (
            f"{case['id']}: incorrect Primary Data Element"
        )
        guidance = finding.expected_condition or ""
        for term in (
            suite["trigger"].split(":", 1)[1],
            suite["condition_value"],
            suite["element"],
        ):
            assert term in guidance, (
                f"{case['id']}: correction guidance must include {term!r}"
            )


def test_rdf_fixtures_have_the_declared_missing_elements():
    baseline = ET.parse(REQUIRED["baseline"]).getroot()
    for case in REQUIRED["cases"]:
        original = select_nodes(
            baseline, case["xml_context"], REQUIRED["namespaces"]
        )
        assert len(original) == 1, (
            f"{case['id']}: expected one baseline target, found {len(original)}"
        )
        assert original[0].tag.rsplit("}", 1)[-1] == case["element"], (
            f"{case['id']}: context does not identify {case['element']}"
        )
        negative = ET.parse(case["fixture"]).getroot()
        assert not select_nodes(
            negative, case["xml_context"], REQUIRED["namespaces"]
        ), f"{case['id']}: targeted element is still present"


def test_rdf_baseline_has_no_required_findings():
    result = validate_file(REQUIRED["baseline"])
    scoped = [
        finding for finding in result.findings
        if finding.rule_id in REQUIRED["rule_ids"]
    ]
    assert len(scoped) == REQUIRED["baseline_count"], (
        f"Unexpected baseline findings: {describe(scoped)}"
    )


@pytest.mark.parametrize(
    "case", REQUIRED["cases"], ids=lambda case: case["id"]
)
def test_rdf_missing_element_produces_expected_finding(case):
    result = validate_file(case["fixture"])
    scoped = [
        finding for finding in result.findings
        if finding.rule_id in REQUIRED["rule_ids"]
    ]
    matching = [
        finding for finding in scoped
        if finding.rule_id == case["rule_id"]
    ]
    other = [
        finding for finding in scoped
        if finding.rule_id != case["rule_id"]
    ]
    assert len(matching) == REQUIRED["matching_count"], (
        f"{case['id']}: incorrect matching count: {describe(scoped)}"
    )
    assert len(other) == REQUIRED["other_count"], (
        f"{case['id']}: unexpected other findings: {describe(other)}"
    )
    for finding in matching:
        check_finding(
            finding, case["row_id"], REQUIRED["severity"],
            case["xml_context"], case["id"],
        )


XSD = "http://www.w3.org/2001/XMLSchema"
_SCHEMA_CHILD_ORDER = {}


def schema_child_order(context):
    """Return the governed xsd:sequence of child names for a context.

    Derived from the governed UAD XML Schema, so that elements the
    harness creates are placed where the schema allows them.
    """
    context_name = context.tag.rsplit("}", 1)[-1]
    if context_name not in _SCHEMA_CHILD_ORDER:
        schema = ET.parse(UAD36_SCHEMA_PATH).getroot()
        complex_types = [
            node
            for node in schema.findall(f"{{{XSD}}}complexType")
            if node.get("name") == context_name
        ]
        assert len(complex_types) == 1, (
            f"Expected one governed complexType named {context_name}, "
            f"found {len(complex_types)}"
        )
        sequences = complex_types[0].findall(f"{{{XSD}}}sequence")
        assert len(sequences) == 1, (
            f"{context_name}: expected one xsd:sequence"
        )
        names = [
            child.get("name")
            for child in sequences[0].findall(f"{{{XSD}}}element")
        ]
        assert all(names) and len(set(names)) == len(names), (
            f"{context_name}: expected uniquely named sequence elements"
        )
        _SCHEMA_CHILD_ORDER[context_name] = names
    return _SCHEMA_CHILD_ORDER[context_name]


def schema_position(context, tag):
    """Index at which a new child must be inserted in schema order."""
    order = schema_child_order(context)
    local = tag.rsplit("}", 1)[-1]
    assert local in order, (
        f"{local} is not a governed child of "
        f"{context.tag.rsplit('}', 1)[-1]}"
    )
    rank = order.index(local)
    for index, child in enumerate(context):
        child_local = child.tag.rsplit("}", 1)[-1]
        assert child_local in order, (
            f"Unexpected baseline child {child_local}"
        )
        if order.index(child_local) > rank:
            return index
    return len(context)


def set_context_state(
    context, suite, trigger_value, state, value, allow_new_trigger=False
):
    """Modify only the trigger and target in the selected XML context."""
    triggers = context.findall(suite["trigger_tag"])
    assert len(triggers) <= 1, "Duplicate trigger elements"
    if not triggers:
        assert allow_new_trigger, "Expected one existing trigger"
        # Insert in governed schema order, not at the end of the context.
        trigger = ET.Element(suite["trigger_tag"])
        context.insert(
            schema_position(context, suite["trigger_tag"]), trigger
        )
    else:
        trigger = triggers[0]

    assert not list(trigger), "Trigger must be scalar"
    assert trigger.get(NIL_ATTRIBUTE) not in {"true", "1"}, (
        "Baseline trigger must not be nil"
    )
    trigger.text = trigger_value

    existing = context.findall(suite["target_tag"])
    assert len(existing) <= 1, "Duplicate dependent elements"
    for target in existing:
        context.remove(target)

    if state != T.Absent:
        target = ET.Element(suite["target_tag"])
        if state in {T.Present, T.Whitespace}:
            target.text = value
        elif state == T.Nil:
            target.set(NIL_ATTRIBUTE, "true")
        # Insert in governed schema order, not next to the trigger.
        context.insert(
            schema_position(context, suite["target_tag"]), target
        )

    # Verify the constructed input before calling production code.
    triggers = context.findall(suite["trigger_tag"])
    assert len(triggers) == 1
    assert triggers[0].text == trigger_value
    assert trigger_value.strip()
    targets = context.findall(suite["target_tag"])
    assert len(targets) == (0 if state == T.Absent else 1)

    if targets:
        target = targets[0]
        assert not list(target)
        if state in {T.Present, T.Whitespace}:
            assert target.text == value
            assert target.get(NIL_ATTRIBUTE) is None
        elif state == T.Empty:
            assert not target.text
            assert target.get(NIL_ATTRIBUTE) is None
        elif state == T.Nil:
            assert target.get(NIL_ATTRIBUTE) == "true"
            assert not target.text


def primary_context(root, suite, case):
    contexts = select_nodes(root, suite["context"], suite["namespaces"])
    assert len(contexts) == suite["context_count"], (
        f"{case['id']}: expected {suite['context_count']} primary "
        f"contexts, found {len(contexts)}"
    )
    return contexts[0]


def conditional_xml(suite, case):
    root = ET.parse(suite["baseline"]).getroot()
    context = primary_context(root, suite, case)
    set_context_state(
        context, suite, case["trigger_value"],
        case["state"], case["target_value"],
    )
    trigger = context.find(suite["trigger_tag"])
    assert trigger is not None
    assert (trigger.text == suite["condition_value"]) == case[
        "condition_result"
    ]
    return ET.tostring(root, encoding="unicode")


@pytest.mark.parametrize(
    "suite,case", CONDITIONAL_CASES, ids=CONDITIONAL_IDS
)
def test_rdf_conditional_required_data(suite, case):
    result = validate_xml(
        conditional_xml(suite, case), case["id"] + ".xml",
        expected_stage=case["stage"],
    )
    check_conditional_result(result, suite, case)


def isolation_xml(suite, case):
    root = ET.parse(suite["baseline"]).getroot()
    subject = primary_context(root, suite, case)
    distractors = select_nodes(
        root, suite["distractor_context"], suite["namespaces"]
    )
    assert len(distractors) == suite["distractor_count"], (
        f"{case['id']}: expected {suite['distractor_count']} distractor "
        f"contexts, found {len(distractors)}"
    )
    distractor = distractors[0]
    assert subject is not distractor, "Contexts must be distinct"
    assert distractor not in list(subject.iter())
    assert subject not in list(distractor.iter())

    set_context_state(
        subject, suite, case["trigger_value"],
        case["state"], suite["supplied_value"],
    )
    subject_before = ET.tostring(subject)

    set_context_state(
        distractor, suite, case["distractor_trigger"],
        case["distractor_state"], suite["supplied_value"],
        allow_new_trigger=True,
    )
    assert ET.tostring(subject) == subject_before, (
        "Editing the distractor changed the subject context"
    )

    trigger = subject.find(suite["trigger_tag"])
    assert trigger is not None
    assert (trigger.text == suite["condition_value"]) == case[
        "condition_result"
    ]
    return ET.tostring(root, encoding="unicode")


def ordered_finding_signatures(result):
    """Compare meaningful finding content, excluding generated identity."""
    fields = (
        "rule_id",
        "row_id",
        "severity",
        "investor",
        "rule_type",
        "data_location",
        "nearest_existing_ancestor",
        "primary_data_element",
        "property_affected",
        "violation_kind",
        "observed_value",
        "expected_condition",
        "finding",
    )
    return [
        tuple(getattr(finding, field) for field in fields)
        for finding in result.findings
    ]


@pytest.mark.parametrize(
    "suite,case", ISOLATION_CASES, ids=ISOLATION_IDS
)
def test_rdf_context_isolation(suite, case):
    original_baseline = suite["baseline"].read_bytes()
    xml_text = isolation_xml(suite, case)
    service = ValidationService()
    first_signature = None

    for _ in range(suite["repeat_count"]):
        result = validate_xml(
            xml_text, case["id"] + ".xml", service=service,
            expected_stage=case["stage"],
        )
        check_conditional_result(result, suite, case)
        signature = ordered_finding_signatures(result)
        if first_signature is None:
            first_signature = signature
        else:
            assert signature == first_signature, (
                f"{case['id']}: repeated validation changed finding "
                "content or order"
            )

    assert suite["baseline"].read_bytes() == original_baseline, (
        f"{case['id']}: baseline file changed"
    )