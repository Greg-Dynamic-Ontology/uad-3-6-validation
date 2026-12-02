# Constraint KG ownership of combined-omission testing

Status: agreed planning direction; not an implemented KG schema or test runner.
Date: 2026-12-02
Companion model: planing-model-v.0.1.txt

## Decision

The constraint knowledge graph (KG) owns constraint classifications and reusable
combined-omission case definitions. The test planner queries a recorded KG
revision and binds those definitions to the data inventory of each source XML.
It must not maintain an independent hard-coded exception list.

Test coverage consists of every individual data-point omission plus selected
combined omissions for classified coupled-constraint exceptions. Removal order
is not a test dimension. Removing A then B and removing B then A identify the
same omission set. This does not imply that removing both produces the union
of the findings from removing each individually.

## Paths and original files

PROJECT_ROOT is the common trunk for resolving project-relative paths.
Originals remain unchanged beneath specs/fannie-mae/, specs/freddie-mac/, and
specs/gse/. No additional preservation copy is required.

Generated XML goes beneath test-files/fannie-mae/, test-files/freddie-mac/, and
test-files/gse/, retaining the source's nested directory structure. Each case
starts from its original XML, never from another generated case. Generated
filenames must distinguish cases; the exact naming convention is undecided.

## Inventory identity: source XML and occurrence-specific XPath

Each inventory entry identifies exactly one occurrence in one original XML.
Its identity combines the source XML identity (project-relative path plus content
hash) with a canonical occurrence-specific XPath. Store namespace bindings with
the XPath and use a consistent prefix convention. Retain the inventory version
and a link to the reusable data-point definition as separate metadata.

Repeated sibling elements require predicates that select the intended occurrence.
A generic XPath matching all addresses is not an occurrence identity. Validate
that each entry resolves to exactly one intended node and that two entries do
not identify the same node. Every occurrence within the agreed inventory scope
needs an entry; whether the scope includes structural containers remains open.
An already absent occurrence has no node to identify; baseline handling remains
an independent design question.

Subject, comparable #1, and comparable #2 addresses are separate entries. Their
shared field definition does not connect them. A dependency exists only where
constraint logic binds particular occurrences together. Conversely, different
XPaths can be coupled by a sum, alternative representation, conditional rule,
or cross-property consistency requirement.

XPaths refer to the original document. Resolve all selected targets before
removing anything, then mutate the saved node references. Otherwise, removing
one sibling can shift positional predicates and target the wrong occurrence.
Source changes require rechecking the inventory against the new source hash.
Ancestor/descendant target overlap requires an explicit mutation policy; until
that policy is defined, flag the case rather than assuming independent removals.

These identity rules preserve the agreed commutative omission-set model. They
do not require removal-order tests or additional hand-written tests; combined
cases continue to be generated from reviewed KG case definitions.

## Logical ownership

| Owner | Information owned |
|---|---|
| Constraint KG | Constraint identity, source evidence, classification, dependencies, scope, applicability, reusable case definitions, and review/version history |
| Per-file data inventory | Concrete data-point identities and locations in a particular source XML |
| Test planner | Queries, applicability evaluation, definition-to-inventory bindings, duplicate elimination, generated cases, and coverage gaps |
| Results graph | Campaigns, generated-file references, execution attempts, actual reports, comparisons, and links back to the definitions used |

The constraint KG and results graph may share a physical database. Their
physical arrangement is undecided; their logical responsibilities are distinct.

## Classification

Every constraint has an explicit classification: INDEPENDENT, COUPLED, or
NOT_YET_CLASSIFIED. A review status is recorded separately. A proposed
classification must not be presented as a reviewed conclusion.

A coupled constraint can have multiple types:

| Type | Meaning |
|---|---|
| ALTERNATIVE_REPRESENTATIONS | Different fields or field groups can satisfy the same requirement |
| GROUP_COMPLETENESS | Several fields must jointly constitute a complete representation |
| MUTUAL_EXCLUSION | Representations or fields must not coexist under specified conditions |
| ARITHMETIC_RECONCILIATION | Values must satisfy a relationship such as a sum |
| COUNT_RECONCILIATION | A declared count must agree with qualifying occurrences |
| CROSS_OCCURRENCE_CONSISTENCY | Related occurrences or properties must agree |
| CONDITIONAL_DEPENDENCY | Conditions or trigger fields affect the requirements on other fields |

Record all participating data-point definitions, including trigger fields, plus
scope: for example, one seller, one structure, all structures, or subject and
comparable properties. Do not classify a rule as independent solely because
its primary-data-element column names one field or its wording begins with If.

## Examples motivating the classification

These examples were read from data/data-constraints.xlsx, Sheet1. They establish
candidate classifications, not completed KG records or executed test results.

| Rule | Excel row | Dependency to represent |
|---|---|---|
| UAD1699 | 656 | Seller name can be supplied by FullName or LastName |
| UAD1695 / UAD1696 | 653–654 | Effective age uses one number or a complete low/high range, with mutual exclusion |
| UAD1237 / UAD1720 | 234, 675 | Depreciation uses a total or all three components, with mutual exclusion |
| UAD1693 | 651 | ADU plus non-ADU counts reconcile to living-unit counts across structures |
| UAD1011 | 12 | Declared ADU count reconciles to unit instances marked as ADUs |
| UAD1250 | 247 | Additional comparison rows match across subject and specified comparable properties |

The workbook has not yet been fully classified. These examples do not establish
the proportion of independent versus coupled constraints.

## Case definition versus concrete test case

A KG case definition is reusable. It records a stable identity/revision, linked
constraints, roles to omit, binding and scope rules, source prerequisites,
selection rationale, review status, and expected-report references when available.
A generated test case binds those roles to actual inventory entries in one XML.

For UAD1699, a proposed definition is:

- Scope: a party with PartyRoleType = PropertySeller.
- Prerequisite: both FullName and LastName occur in that party's inventory.
- Combined omissions: omit those two occurrences, retaining the seller role.
- Expected rule-level consequence: UAD1699 reports the missing seller name.

With both fields initially present, omitting either one leaves the other name
available. Omitting both satisfies the rule's failure condition. This is inferred
from the rule, not an observed execution. The expected complete report must
also account for any other affected constraints.

If a source lacks one of those fields, do not invent it or bind a name from a
different party. Record that the definition cannot be instantiated as specified.
Individual omissions for the entries that are present are still generated.

## Planning procedure

1. Pin the KG revision and record the selection query/criteria for the campaign.
2. Query classifications and reviewed combined-omission case definitions.
3. Record unclassified constraints, pending reviews, and coupled constraints
   without reviewed definitions as unresolved coverage work.
4. For each source XML, validate its inventory and register every singleton
   omission case.
5. Evaluate each retrieved definition's applicability and bind its roles within
   the stated occurrence scope. Generate only the bindings selected by that
   definition; do not automatically enumerate all inventory subsets.
6. Register each selected combined set using an unordered set of stable
   inventory identities. Canonical sorting is for duplicate detection, not
   for generating removal-order tests.
7. If multiple definitions produce the same case, generate one case and retain
   all its definition, constraint, and coverage links.
8. Construct the generated XML from the original, verify intended changes,
   and record its project-relative path and content hash.
9. Associate expected report content for the entire omission set. Do not
   assume that individual reports can simply be joined.
10. Queue eligible cases under the campaign's request schedule and retain
    execution results without overwriting history.

Physical case identity includes the source identity/content hash, inventory
version, canonical omission set, and mutation method. Definition revisions
and expected-report revisions remain attached to the campaign's case coverage
and executions, even when identical generated XML is reused.

## Coverage gaps and failures

- KG unavailable or pinned revision unavailable: stop planning with a preparation
  failure; do not claim a complete campaign from singleton tests alone.
- Not applicable to this source: record the reason, without claiming execution.
- Ambiguous binding or unresolved prerequisites: record a gap; do not guess.
- No source supports a reviewed definition: report it as uncovered across the
  campaign, even if it was not applicable to each individual source.
- Missing expected report: record expectation preparation as outstanding. Whether
  to execute such a case for observation remains undecided; it cannot receive a
  confirmed match without an expectation.
- Submission, timeout, or infrastructure failure: keep separate from validation
  findings and report mismatches.

The web view should distinguish definition availability, source/binding coverage,
executed cases, report matches, discrepancies, and operational failures.

## Mandatory schema gate before data validation

Decision: schema validation must pass before data validation occurs. This is
required validator behavior, not merely a test-runner filter. Parsing a document
or finding VALUATION_ANALYSIS in the expected namespace does not establish that
the document satisfies the governed XSD.

| Schema outcome | Data validation | Report and coverage treatment |
|---|---|---|
| PASS for the submitted XML | May execute selected data constraints | Record actual data-stage coverage and findings |
| XML parsing failure or completed schema rejection | Must not execute | Retain parsing/schema findings; mark data stage NOT_RUN_SCHEMA_GATE |
| Schema assessment unavailable, interrupted, or incomplete | Must not execute | Record an operational error/incomplete assessment; mark data stage NOT_RUN_SCHEMA_GATE |

Record the exact input hash and schema identity/version/hash. A schema pass for
the original file or another generated case does not authorize data evaluation
of this modified file. Overall success still requires the data checks to complete
and meet their acceptance criteria; schema success alone is not overall success.

A schema-rejected test case can correctly match an expected schema-failure report,
but does not exercise data constraints. Keep report-comparison success distinct
from the submitted XML's validation success and from data-constraint coverage.
If a case expected to reach data validation is schema-rejected, retain that
mismatch instead of silently changing the expectation. Do not expect downstream
data findings when the required gate blocks their evaluation.

For a schema-invalid input, record any observed data-stage execution as a
SCHEMA_GATE_VIOLATION, even if the final overall result is non-passing. Merely
suppressing data findings is not sufficient: the evaluator must not be invoked.
A report with no data findings alone does not prove non-execution. Capture stage
execution evidence; if unavailable, report the gate as unverifiable.

Absent, empty, and whitespace-only values remain distinct input representations.
A representation rejected by the schema never reaches the data-level missing-value
check. If accepted by the schema, data validation then applies the missing-value
policy. This decision does not require identical full reports for all three
representations, and does not yet select which mutation variants to generate.

## Current implementation discrepancy — OPEN

Source inspection on 2026-12-02 identified a mismatch with the required gate:

- app/services/validation.py, lines 128–132: evaluate_required_data is invoked
  when root is not None and schema_assessment is not None. There is no
  schema_assessment.schema_valid prerequisite at that gate.
- The same file, line 190: schema_valid contributes to the overall passed value.
  This prevents an overall pass but does not prevent data evaluation.
- app/services/account_cycle_validation.py, line 236: the customer-cycle path
  calls that validation service. The later check at line 240 checks well_formed
  rather than schema_valid; it cannot prevent evaluation already performed.

These are observations of saved source, not a fresh runtime reproduction. Line
numbers identify the inspected revision and can move as code changes. The
application has not been changed as part of this documentation update.

Remediation and verification remain outstanding. Acceptance of a future fix
requires evidence that schema rejection and assessment errors do not invoke data
evaluators, that schema success permits normal data evaluation, that reports
identify blocked stages accurately, and that affected regression tests pass.
Do not mark this discrepancy resolved merely because the model documents it.

## Versioning and continuing updates

New classifications and case definitions receive new revisions. Campaigns retain
the revisions they used. An active campaign does not silently change when the KG
is updated; a new campaign or explicit campaign revision adopts the new knowledge.
Historical execution evidence remains linked to its original definitions.

## Measuring constraint dependency

The model records three measures rather than treating graph complexity as a
single score. These are planned measurements; no numerical results or claim
that UAD has low coupling have yet been established.

### Dependency projection

Measure a versioned dependency view for each source XML, not every KG edge.
A node is a concrete inventory entry identified by source XML identity plus
occurrence-specific XPath. An edge connects distinct occurrences bound together
by constraint logic. Include trigger fields and potentially relevant conditional
dependencies, not merely constraints currently producing findings. Record
inapplicable exclusions and unresolved bindings.

Exclude administrative/provenance links and connections inferred only from a
shared element name, reusable data-point definition, similar XPath, or document
membership. Keep reusable KG definitions separate from concrete occurrence nodes.

Use a simple undirected graph with no self-loops or parallel edges. Multiple
constraints connecting the same pair produce one edge with multiple constraint
references. For one bound constraint involving k distinct occurrences, connect
each unordered pair while retaining the original multi-point relationship and
binding. Pairwise edges describe coupling; they do not substitute pairwise tests
for the original rule or its KG-defined test cases.

Populate all inventoried occurrence nodes before adding edges, including isolated
nodes. Do not merge repeated occurrences or same-name nodes across source files.
Compute and display the three measures per source XML and inventory version.
Any future corpus summary must explicitly describe its aggregation; it must not
present the artificial separation between files as evidence of independence.

### The three measures

| Measure | Calculation | Interpretation |
|---|---|---|
| Isolated-node percentage | 100 × I / N, where I is the number of degree-zero nodes and N is the complete selected node count | Fraction having no known dependency edge in the selected projection |
| Connected-component size distribution | For each size, count the components of that size; also report total components and largest component size/share | Shows the independent islands in the represented dependency view and whether one large group dominates |
| Density within each component | 2 × m / [n × (n − 1)], where n and m are that component's node and distinct edge counts | Fraction of possible internal pair connections that are present |

For an empty graph, isolated percentage and largest component size/share are
not applicable; the component count is zero. For singleton components, record
density zero by convention rather than dividing by zero. Retain numerator and
denominator counts, component membership, and source constraint references.

Density follows the standard simple undirected graph definition:
https://networkx.org/documentation/stable/reference/generated/networkx.classes.function.density.html

Connected components follow:
https://networkx.org/documentation/stable/reference/algorithms/generated/networkx.algorithms.components.connected_components.html

### Interpretation and limitations

Many small components can support organizing the work into independent groups.
However, a graph can have low density and still contain a large connected
component: a shared trigger can connect numerous otherwise simple constraints.
A single multi-point constraint also creates a dense component in this projection.
Consequently, the three measures should be read together with the underlying
constraint identities and logic, not interpreted as a universal difficulty score.

Unknown classifications or unresolved participant bindings can hide edges.
Mark such measurements provisional, disclose the unresolved counts, and describe
isolated nodes as having no *known* connection. Do not classify them as reviewed
independent nodes merely because the projection currently gives them degree zero.
Component separation is only as reliable as the captured dependency model.

The measures do not prove validator correctness or complete test coverage. They
neither eliminate reviewed combined-omission definitions nor require enumerating
all subsets within a component. The KG case definitions continue to determine
which combined-omission tests are generated.

### Recording and display

Before generating each source XML's cases, the planner computes the measures from the
pinned KG revision and versioned projection definition. Record source path/hash,
inventory version, selection scope,
node-identity rules, review/binding completeness, calculation time, counts,
component membership, and originating constraint links. Link the campaign to
that measurement in the results graph.

The web page displays the isolated-node percentage, component size distribution
and largest component, and a table of component densities with node/edge counts.
Users can follow a component to its constraints, case definitions, and results.
Display provisional status and unresolved dependency work alongside the metrics.

KG revisions produce new measurements without overwriting history. Comparisons
must use compatible node universes and projection rules, or explicitly identify
those differences. Changed numbers alone do not establish changed coupling if
the measured scope also changed.

## Remaining decisions

The precise KG vocabulary, query and binding syntax, review workflow, and selected
combined sets still need definition. Mutation
semantics, baseline handling, full-report expectation authoring/comparison,
filename convention, request pacing, and retry rules also remain open.

This document records the agreed ownership and selection model. It neither
implements that model nor claims exhaustive coverage of all omission subsets.