@IT-88 @deferred @post-mvp
Feature: Identify repeat property validation activity without inferring borrower rate shopping
  As an authorized service analyst
  I want to identify repeat validation activity concerning the same property
  So that potential future services can be evaluated without exposing customer activity or asserting unsupported borrower behavior

  # Deferred beyond MVP 1.0.
  # This feature records a future opportunity, not authorization to enable it.
  # References IT-87's distinction between property, appraisal, and submission identity.
  # Preserves existing account authorization and information-security requirements.
  # Earlier feature, code, test, and setup files remain historical records.
  #
  # Repeat activity may reflect revisions, lender transfers, review appraisals,
  # different appraisal methods, or separate transactions.
  # Repeat activity alone is not evidence that a borrower is shopping for rates.
  # UAD observes only submissions made to UAD.
  #
  # Decisions required before implementation:
  # - Approved analytical purpose and permitted users.
  # - Applicable customer notice, consent, and contractual permissions.
  # - Property normalization, matching confidence, and correction policy.
  # - Permitted analytical fields and retention periods.
  # - Minimum aggregation and suppression rules preventing account inference.
  # - Whether any customer-facing output is justified and authorized.
  # No numeric thresholds or retention periods are established here.

  Background:
    Given validation submissions remain owned by their authorized customer accounts
    And property identity is distinct from appraisal identity and submission identity
    And a property address hash is not treated as anonymization
    And cross-account analysis is disabled unless its purpose and access policy are explicitly approved

  @IT-88R1
  Rule: Property matching preserves the distinction between appraisals and revisions

    @IT-88R1S1
    Scenario: Recognize revisions as submissions of one appraisal
      Given multiple submissions explicitly reference the same appraisal
      And they identify the same subject property
      When repeat property activity is assessed
      Then the submissions remain distinguishable as revisions
      And they are not counted as separate appraisals solely because their XML content hashes differ
      And their original submission identities and provenance remain unchanged

    @IT-88R1S2
    Scenario: Recognize separate appraisals concerning the same property
      Given separate appraisal records identify a consistently matched subject property
      And their explicit appraisal identities differ
      When repeat property activity is assessed
      Then the result identifies repeat activity concerning that property
      And the separate appraisal identities remain distinct
      And a matching address does not merge their entitlements or histories

    @IT-88R1S3
    Scenario: Preserve uncertainty in property matching
      Given subject-property addresses are missing, ambiguous, or inconsistent
      When the approved matching policy cannot establish a reliable match
      Then the records are not presented as a confirmed property match
      And the uncertainty is retained
      And a matching hash alone does not override conflicting property information

    @IT-88R1S4
    Scenario: Distinguish observed appraiser and method differences
      Given separate appraisals are reliably matched to the same property
      And permitted source data explicitly identifies different appraisers or appraisal methods
      When an authorized analysis describes the activity
      Then it distinguishes the observed differences supported by that data
      And missing appraiser or method information remains unknown
      And different customer accounts alone do not establish different appraisers

  @IT-88R2
  Rule: Repeat property activity does not establish borrower rate shopping

    @IT-88R2S1
    Scenario: Describe repeat activity without asserting borrower intent
      Given multiple appraisals concern the same property
      When an authorized analysis reports that observation
      Then it describes the observation as repeat property validation activity
      And it does not assert that a borrower is shopping for rates
      And it does not infer the number of loan applications or lenders contacted
      And it does not infer that the submissions concern the same borrower or transaction

    @IT-88R2S2
    Scenario: State the limits of observed activity
      Given an authorized analysis summarizes repeat property activity
      When its findings are presented
      Then the findings state that coverage is limited to submissions observed by UAD
      And they distinguish observed facts from unresolved explanations
      And they acknowledge that revisions, transfers, reviews, or separate transactions may explain repeat activity
      And absence of repeat activity is not presented as evidence that no rate shopping occurred

    @IT-88R2S3
    Scenario: Prevent unsupported adverse conclusions
      Given repeat property activity has been identified
      When that observation is processed or presented
      Then it does not automatically label a borrower or appraiser as suspicious
      And it does not alter validation findings or passing status
      And it does not change credit charges or resubmission eligibility
      And it does not trigger an adverse customer decision under this feature

  @IT-88R3
  Rule: Cross-account analysis requires explicit authorization and purpose

    @IT-88R3S1
    Scenario: Keep the deferred capability disabled
      Given the analytical purpose or required privacy policy has not been approved
      When cross-account repeat property analysis is requested
      Then the request is denied
      And no cross-account analytical output is produced
      And ordinary account-scoped validation continues under its existing rules

    @IT-88R3S2
    Scenario: Enforce analytical permission separately from account administration
      Given a user can administer or validate reports for a customer account
      But the user has no approved cross-account analytical permission
      When the user requests cross-account property activity
      Then the request is denied
      And account administration alone does not grant analytical access
      And no other account's activity is disclosed

    @IT-88R3S3
    Scenario: Limit authorized analysis to its approved purpose
      Given an analyst has current permission for a defined analytical purpose
      When the analyst requests repeat property activity
      Then access is restricted to the approved scope and necessary fields
      And the analytical access is audited
      And a request outside that purpose or scope is denied

    @IT-88R3S4
    Scenario: Recheck analytical permission after access is removed
      Given an analyst previously had cross-account analytical access
      And that access has been removed
      When the analyst requests or retrieves an analytical result
      Then current authorization is checked
      And access is denied
      And a previously issued result identifier does not bypass the denial

  @IT-88R4
  Rule: Customer interfaces do not reveal another account's activity

    @IT-88R4S1
    Scenario: Preserve account isolation during ordinary validation
      Given another account has submitted an appraisal concerning the same property
      When a customer validates or retrieves its own report
      Then the customer receives only its authorized validation information
      And the response does not disclose whether another account submitted that property
      And it does not disclose another account's identity, appraiser, method, timing, or results

    @IT-88R4S2
    Scenario: Reject property-hash probing
      Given a customer knows or can calculate a property's address hash
      When the customer uses that hash to request cross-account activity
      Then the hash does not grant access
      And the response does not reveal the existence or absence of another account's submissions

    @IT-88R4S3
    Scenario: Prevent disclosure through analytical summaries
      Given an analytical summary is proposed for release beyond its restricted analytical audience
      When the output is evaluated against the approved disclosure policy
      Then small groups and identifying details are suppressed as required
      And related queries are considered when assessing account inference
      And output is withheld when the required privacy protections cannot be established
      And no customer-facing release occurs without explicit authorization

  @IT-88R5
  Rule: Analytical evidence is limited, traceable, and governed

    @IT-88R5S1
    Scenario: Retain only information necessary for the approved analysis
      Given repeat property analysis has been authorized
      When analytical records are created
      Then only fields necessary for the approved purpose are retained
      And borrower identity and full appraisal content are not copied merely to detect repeat property activity
      And retained identifiers remain protected as sensitive linked information
      And the approved retention and deletion policy applies to derived records

    @IT-88R5S2
    Scenario: Record how an observation was derived
      Given an authorized analysis identifies repeat property activity
      When the observation is recorded
      Then restricted provenance identifies the permitted source records
      And it records the matching policy version and analysis time
      And it records relevant matching uncertainty
      And provenance is subject to the same access restrictions as the observation

    @IT-88R5S3
    Scenario: Correct an observation after a property match is disproved
      Given a recorded observation depends on a property match
      And authorized review establishes that the match was incorrect
      When the correction is applied
      Then affected analytical observations are corrected or withdrawn
      And the correction is auditable
      And original account-owned validation results are not rewritten
      And later authorized retrieval does not present the disproved match as current fact