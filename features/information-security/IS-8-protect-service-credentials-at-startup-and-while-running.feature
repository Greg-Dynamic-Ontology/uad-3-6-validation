@IS-8
Feature: Protect UAD's service credentials at startup and while running
  As a UAD operator
  I want UAD to ask for its credentials when it starts locally, hold them only in memory, and keep them out of
  places that copy or print the environment
  So that a crash, a diagnostic tool, or a program UAD starts cannot expose them

  # New security iteration implementing ADR-0024 (Protected Configuration for
  # Payment Secrets, accepted 2026-12-10): rule 3a (local startup prompt),
  # rule 3b (injected settings in shared environments), rule 3c (only the
  # launcher prompts), rule 4 (one loader, held in memory, scrubbed, no core
  # dumps) and rule 6 (fail closed).
  # Related iterations: IS-4 (payment secrets; IS-4R2S3 builds the payment
  # settings loader that IS-8R2 extends to every credential) and IT-2 (WorkOS
  # sign-in, whose credentials this feature also covers).
  # "Credentials" means every setting listed in ADR-0024 rule 3. "Secret"
  # credentials are WORKOS_API_KEY, WORKOS_COOKIE_PASSWORD and the secret
  # UAD_PAYMENT_* settings; identifiers such as WORKOS_CLIENT_ID are not secret.
  #
  # Deliberately left open (ADR-0024 follow-ups):
  # - Whether the launcher may fill prompts from Windows Credential Manager.
  # - Whether a local start keeps generating a new session-cookie key each time.
  # - The hosting platform (Railway is the leading option, not confirmed).
  # - Starting the server inside the launcher's own process.
  # Accepted risks that application tests cannot verify, and which this feature
  # does not claim to cover: memory dumps or debuggers run by an administrator,
  # and the starting environment kept in /proc/<pid>/environ on Linux.

  Background:
    Given UAD needs privileged credentials for WorkOS sign-in
    And UAD needs privileged payment-provider credentials when payments are configured

  @IS-8R1
  Rule: A local start asks for credentials, and only the launcher asks

    @IS-8R1S1
    Scenario: Ask for missing credentials when UAD is started locally
      Given an operator starts UAD with the local launcher
      And a required credential was not already supplied in the launching session
      When the launcher prepares to start UAD
      Then it asks the operator for each missing credential
      And secret credentials are not displayed while they are typed
      And credentials already supplied in the launching session are used without asking
      And no credential is written to a file, the Windows registry, or the command history

    @IS-8R1S2
    Scenario: Never wait for input when UAD is started without the launcher
      Given UAD is started directly, as a hosting platform or test run starts it
      And a required credential is missing
      When UAD starts
      Then UAD does not wait for anyone to type a credential
      And operations that need the missing credential are unavailable rather than attempted
      And the diagnostic names the missing setting without disclosing any credential value

  @IS-8R2
  Rule: Credentials are read once, held in memory, and removed from the environment

    @IS-8R2S1
    Scenario: Use the credentials that were supplied at startup
      Given UAD has started with its credentials
      When a setting in the process environment is later changed or removed
      Then UAD continues to use the credential it read at startup
      And a replacement credential takes effect only after UAD is restarted

    @IS-8R2S2
    Scenario: Remove secret credentials from the process environment after reading them
      When UAD has read its credentials at startup
      Then secret credentials are no longer present in UAD's process environment
      And a program started by UAD does not receive them
      And non-secret identifiers may remain in the environment

    @IS-8R2S3
    Scenario: Read secret credentials only through the settings loader
      When any part of UAD needs a secret credential
      Then it obtains the credential from the settings held in memory
      And no other part of UAD reads a secret credential from the process environment

    @IS-8R2S4
    Scenario: Keep secret values hidden when settings are displayed
      When UAD's settings are printed, logged, or inspected for diagnosis
      Then each secret value is masked
      And the setting names remain visible
      And non-secret identifiers may be shown

  @IS-8R3
  Rule: Shared environments are hardened against exposing credentials

    @IS-8R3S1
    Scenario: Do not write process memory to disk when UAD crashes
      Given UAD runs in a shared environment
      When UAD starts
      Then the operating system is prevented from writing a core dump of UAD's memory

    @IS-8R3S2
    Scenario: Show no internal settings on error pages
      Given UAD runs in a shared environment
      When a request causes an unexpected error
      Then the response does not show settings, credentials, or internal program state
      And it retains a safe identifier for investigating the error

    @IS-8R3S3
    Scenario: Keep sign-ins valid across restarts in a shared environment
      Given UAD runs in a shared environment with a supplied session-cookie key
      And a user is signed in
      When UAD restarts
      Then the user's unexpired sign-in remains valid
      And a missing session-cookie key prevents sign-in rather than UAD creating a temporary key
