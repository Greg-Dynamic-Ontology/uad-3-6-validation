# ADR-0024: Protected Configuration for Payment Secrets

- Status: Accepted (approved by Greg, 2026-12-10)
- Date: 2026-12-10 (revised 2026-12-10: local startup prompt, explicit credential list, environment scrub and core-dump rules, cookie-key note, glossary)
- Related decisions: ADR-0022 (UAD 3.6 MVP Commercialization Features),
  ADR-0023 (Payment Processor Connected to a Business Bank Account),
  ADR-0025 (Appraiser-Level Accounts and Client Rosters)
- Related iteration: IS-4 (Protect payment secrets and sensitive information),
  in particular IS-4R2S2, IS-4R2S3 and IS-4R2S4
- Scope: How UAD obtains its privileged credentials (WorkOS now, payment
  provider later), how it holds them while running, and who may access them.
  The title still says "payment secrets" because the ADR started there; the
  rules apply to every credential named in rule 3.

## Context

IS-4R2S2 requires that, when a payment environment is configured:

1. Privileged secrets are obtained through an approved protected mechanism.
2. Real secrets are not embedded in tracked source, feature files, fixtures,
   or setup files.
3. Access is limited to authorized operators and required service identities.

Requirement 2 is tested and green: Git ignores `.env`, `.env.*`, `*.pem`
and `*.key`, no such file is tracked, and tracked files contain no
real-format secret. Requirements 1 and 3 cannot be tested until the
mechanism is decided. This ADR decides it.

The IS-4 feature states that it does not select a secret-management
product. This ADR therefore decides the mechanism and its rules, not a
vendor.

### Current state (observed 2026-12-10)

- UAD reads its existing privileged credentials (`WORKOS_API_KEY`,
  `WORKOS_COOKIE_PASSWORD`) from the process environment through
  `os.environ`. The application code does not load a `.env` file, although
  `python-dotenv` is a declared dependency.
- When a required WorkOS setting is missing, the affected operation fails
  closed with HTTP 503.
- No payment-provider credential is configured by name. A provider adapter
  is injected as `customer_validation_entry._checkout_provider` and holds
  any credentials itself. No processor has been selected (ADR-0023).
- Test credentials, including `WORKOS_CLIENT_ID` and `WORKOS_API_KEY`, are
  kept in Greg's password manager (mSecure), as documented in
  `docs/testing/testing-credentials-source.md`. They are copied into place by
  hand. No public mSecure API or command-line tool is known. That is
  unverified; check mSecure's current documentation.
- A `.env` file exists in the project root and is ignored by Git. Its
  contents were not read. The application code does not load it.
- The `keyring` Python package is not installed in `.venv` and is not a
  declared dependency.
- **UAD already prompts for WorkOS credentials at startup locally.**
  `run-app-dev.bat` clears `WORKOS_CLIENT_ID` and `WORKOS_API_KEY`, sets the
  local callback URI, and starts `utilities\customer-validation\run_server.py`.
  That launcher asks for the Client ID (visible) and the API key (hidden, with
  `getpass`), generates a fresh `WORKOS_COOKIE_PASSWORD` when none is set,
  checks the callback URI, and passes the values only to the uvicorn server
  process it starts. Nothing is written to disk.
- After startup, the application reads the WorkOS settings from
  `os.environ` again on each request that needs them (for example in
  `app/main.py` and `app/api/customer_validation_entry.py`). It does not keep
  one in-memory copy.
- The source code is hosted on GitHub at
  `https://github.com/Greg-Dynamic-Ontology/uad-3-6-validation` (Greg,
  2026-12-10; matches the checkout's `origin` remote).
- The only GitHub Actions workflow, `.github/workflows/pages.yaml`, publishes
  the static `site/` folder to GitHub Pages through the `github-pages`
  environment. GitHub Pages serves static files only and cannot run the
  FastAPI application. Everything it publishes is public, customer-visible
  content.
- No runtime host for the FastAPI application has been confirmed yet. The
  leading option (Greg, 2026-12-10, not final) is Railway for UAD, with
  GraphDB Free self-hosted in a Docker container on the same platform, served
  under the DynamicOntology.com domain. GitHub holds only code and CI, and no
  payment processing runs there. Payment processing has no shared deployment
  yet.

### Where `WORKOS_COOKIE_PASSWORD` comes from

`WORKOS_COOKIE_PASSWORD` is **not** a value WorkOS gives you, so it is not
in the WorkOS dashboard and it was never in mSecure. Nothing was missed in
setup. It is UAD's own key for encrypting the sign-in session cookie that
UAD stores in the user's browser. WorkOS's AuthKit guide
(`docs/workos/authkit.md`, "Save the encrypted session") says to create this
key yourself.

- **Locally today:** `run_server.py` creates a new key each time it starts,
  unless one is already set. You never type it or store it. The only effect
  is that everyone is signed out when UAD restarts.
- **On Railway (staging or production):** it must be one stable key, or
  every restart or second container would sign everyone out. Create it once
  per environment, save it in mSecure as the master copy (for example an
  entry named "UAD staging cookie key"), and paste it into that environment's
  Railway variables. From the project root, this cmd command prints a new key
  once, to copy into mSecure (UAD's launcher requires this Fernet format):
  `.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
  Don't paste the key into chat, email or a ticket. Use a different key for
  staging and for production.

## Glossary

Plain meanings of the security and platform terms in this ADR. Each entry
ends with what the term means for UAD.

| Term | Plain meaning | In UAD this means |
| --- | --- | --- |
| Secret (privileged credential) | A value that grants access, so any person or process that has it can pretend to be UAD when talking to that service. | `WORKOS_API_KEY`, `WORKOS_COOKIE_PASSWORD`, the payment provider's API key and signing secret, and GraphDB admin passwords. |
| Identifier (not secret) | A value that names something but grants nothing by itself. | `WORKOS_CLIENT_ID`, `WORKOS_REDIRECT_URI`, the merchant account id. They may be shown or logged. |
| Environment variable | A named value the operating system hands a program when it starts. Child programs inherit a copy. | How Railway and CI give UAD its settings. Locally, the launcher passes values this way today. |
| Process environment | The full set of environment variables one running program holds. | What `os.environ` shows inside UAD. Rule 4 removes secrets from it after reading them. |
| Injected (by the platform) | The hosting platform places values into the program's environment as it starts it. | Railway supplies UAD's settings this way; nobody types them. |
| Protected secret feature / secret store | A part of the hosting platform that keeps secrets encrypted, limits who can see them, and hands them to the program. | Railway's per-service variables, if Railway is confirmed. |
| Sealed variable | A Railway variable whose value can be used by the service but can no longer be viewed in the dashboard after it is saved. | How UAD's secrets should be stored on Railway (to be verified when the account is set up). |
| Private network | Network addresses only reachable from inside the hosting platform, not from the internet. | GraphDB is reachable only by UAD, never directly from the internet. |
| Shared environment | A copy of UAD that runs on a server for others to use. | Staging (for testing) and production (for customers). |
| Sandbox / test mode vs production | A provider's practice mode, where no real money moves, versus its live mode. | `UAD_PAYMENT_ENVIRONMENT` says which one; sandbox credentials never work in production, or the reverse. |
| CI (continuous integration) | Automatic test runs on a server whenever code is pushed. | GitHub Actions. Today it only publishes the `site/` folder. |
| GitHub environment secret | A secret stored in GitHub and handed only to jobs that use a named, protected environment. | Used only if a CI job ever needs sandbox payment credentials (rule 2). |
| Repository secret | A secret stored in GitHub and available to every workflow in the repository. | A weaker fallback, used only if environments aren't available. |
| Protected branch / required reviewer | GitHub settings that limit which branches can deploy and require a named person to approve each run. | Guards around any CI job that receives a secret. |
| Fork pull request | A change proposed from someone else's copy of the repository. | Must never receive UAD's secrets, because the outside author controls its code. |
| GitHub Pages | GitHub's free hosting for static web pages. Everything it serves is public. | Publishes `site/`, so it must never receive any secret. |
| Fail closed | When something needed is missing or wrong, refuse to proceed, rather than guess or carry on with a default. | A missing or mismatched setting makes the affected operation return HTTP 503, never fall back to other credentials. |
| HTTP 503 | The web response that means "service unavailable right now". | What payment or sign-in operations return when their settings are missing. |
| Diagnostic | A message meant for an operator to work out what went wrong. | Names the setting that is missing, never its value. |
| Launcher | A small program that prepares settings and then starts the real application. | `run-app-dev.bat` and `run_server.py`. Only the launcher prompts for credentials. |
| Hidden input | Typing that is not echoed to the screen. | Secret prompts use Python's `getpass`, so the API key doesn't appear as you type. |
| Loader | The one piece of code that reads all settings at startup. | The single module required by rule 4 (not yet built); the rest of UAD asks it, not the environment. |
| In-memory holder | An object that keeps values only in the running program's memory, never on disk. | Where UAD keeps its settings from startup until it stops. |
| Redacted printed form | When an object is printed or logged, secret values show as a mask instead of the real value. | Printing the holder shows, for example, `WORKOS_API_KEY=********`. |
| Scrub (the environment) | Remove a secret from the program's environment after it has been copied into memory. | Rule 4: once read, secrets are deleted from `os.environ`, so later tools or child programs can't see them. |
| Subprocess / child process | A separate program started by another program. It inherits a copy of the environment. | Any program UAD starts after the scrub does not get the secrets. |
| Worker / reloader | Extra processes a web server can run: workers share the load, the reloader restarts the app when code changes. | Each one would need to read and scrub for itself, so shared environments run one worker per container. |
| Crash reporter / error tracker | Tools that send details of a failure, often including the environment, to a log or service. | They see no secrets after the scrub. |
| Debug page / debug mode | A detailed error page for developers that can show settings and internal values. | Always off in staging and production. |
| Core dump | A file of a program's whole memory, written when it crashes, for later investigation. | Turned off in staging and production, so a crash doesn't write secrets to disk. |
| Core-file size limit | An operating-system setting for the largest core dump a program may write. Zero means none. | UAD sets it to zero at startup on Linux shared environments. |
| Memory dump / debugger | Other ways to read a running program's memory, usually needing administrator rights. | A residual risk: the in-memory copy can still be read this way. |
| Administrator / root | The all-powerful account on a machine (root on Linux). | Can read anything, including UAD's memory; that is accepted and limited by controlling who has it. |
| Container | A packaged, isolated copy of a program and what it needs, run on a shared server. | How Railway runs UAD and GraphDB. UAD should run alone in its container, as its own user. |
| `/proc/<pid>/environ` | A Linux file that shows the environment a running program started with. | Still shows the starting environment after the scrub; only the same user or root can read it. |
| Accepted (residual) risk | A risk that remains after the controls, written down and knowingly accepted. | Memory dumps, `/proc/<pid>/environ`, and the brief moment Railway's variables exist at startup. |
| Windows Credential Manager | The Windows feature that stores saved passwords for the signed-in user. | An optional place to keep test credentials so the launcher can fill its prompts (rule 3d, open). |
| keyring | A Python library that reads and writes the operating system's password store, such as Credential Manager. | How the launcher would reach Credential Manager, under the service name `uad`. Not installed today. |
| Backend (keyring) | The actual store keyring uses on a given machine. | Credential Manager on Windows; none on Railway or CI, so keyring is never used there. |
| Password manager / master record | The one trusted place where the authoritative copy of each credential is kept. | mSecure. Every other copy is entered from it, and a rotation updates mSecure first. |
| `.env` file | A plain text file of settings that some tools load at startup. | Retired for secrets, because anyone or anything that copies the file gets them. |
| Secret manager / vault | A dedicated service that stores secrets and hands them out at runtime to programs that prove who they are. | Option B, a possible later upgrade. |
| Encrypted secrets in Git (sops, git-crypt) | Tools that store encrypted secrets inside the code repository. | Option D, rejected. |
| Fernet key | A specific format of encryption key (44 characters of letters, digits, `-`, `_` and `=`) used by Python's `cryptography` library. | The required format for `WORKOS_COOKIE_PASSWORD`; `run_server.py` checks it. |
| Session cookie / sealed session | A small value the browser keeps so you stay signed in. "Sealed" means it is encrypted so the browser can't read or change it. | UAD encrypts the WorkOS session with `WORKOS_COOKIE_PASSWORD`. A new key signs everyone out. |
| Notification signing secret | A secret shared with the payment provider, used to prove that a payment message really came from the provider. | `UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET`; messages that fail the check are rejected (IS-3). |
| Merchant account | The business's account with the payment processor that receives the money. | `UAD_PAYMENT_MERCHANT_ACCOUNT_ID`; UAD checks payments went to the expected one. |
| Rotation | Replacing a secret with a new one on purpose, then cancelling the old one. | Add the new value, restart, check it works, then revoke the old one at the provider (IS-4R2S4). |
| Revoke | Cancel a secret at its issuer so it stops working everywhere. | The last step of rotation, or the first step after a leak. |
| MFA (multi-factor authentication) | Signing in with something beyond a password, such as a phone code. | Required for anyone who can see or change UAD's secrets on Railway or GitHub. |
| Operator | A named person allowed to manage the running service and its secrets. | At launch, only Greg. |
| Service identity | The account a program itself uses, as opposed to a person's account. | Only the UAD service of the matching environment receives that environment's secrets. |
| Access control / audit | Rules about who may do what, and a record of who did it. | Provided by Railway's and GitHub's roles and logs. |
| Access review | A periodic, written check of who actually has access and whether MFA is on. | How rule 7 is verified, since application tests can't see platform settings. |

## Options Considered

### Option A: Environment variables injected by the hosting platform's secret store

The platform (or its secret store) injects secrets into the UAD process
environment at start. UAD reads them only from the environment.

- Matches how UAD already loads WorkOS credentials.
- Keeps the application vendor-neutral. Any platform with a protected secret
  feature can supply the variables.
- Platform roles provide access control and audit.
- Limits: environment variables can leak through crash dumps or debug
  endpoints that print the environment. Rule 4 reduces this by reading each
  secret once, removing it from the environment, and turning core dumps off.
  Rotation means restarting the process.

### Option B: A dedicated secret manager queried at runtime

UAD fetches secrets from a managed service (for example a cloud key vault
or HashiCorp Vault) using its own service identity.

- Strong access control, audit and rotation, and secrets never sit in the
  process environment.
- Adds an SDK, a network dependency at startup, and a choice of cloud or
  vendor, which the IS-4 feature deliberately leaves open.
- Can be adopted later behind the same loader interface, if the hosting
  decision favors it.

### Option C: A `.env` file on the server

- Simple, but it puts a plaintext secret file on disk that backups and
  copies can capture, and access depends only on file permissions.
- Rejected for any shared or production environment, and retired for local
  secrets in favor of the startup prompt (rule 3a).

### Local developer secrets (sub-decision)

| Option | Cost | Outcome |
| --- | --- | --- |
| Prompt at startup, values copied from mSecure, held in memory | Free | **Chosen** (rule 3a; Greg, 2026-12-10; already how `run-app-dev.bat` works) |
| Windows Credential Manager through Python `keyring` | Free, built into Windows | Optional fill for the prompt only, if approved (rule 3d) |
| 1Password CLI (`op run`) | Paid | Not chosen; would replace mSecure |
| Bitwarden Secrets Manager CLI (`bws`) | Free tier | Not chosen; adds a second vault |
| `.env` file | Free | Retired for secrets: plaintext file on disk |
| Set variables in the shell by hand or with a helper `.bat` | Free | Not needed; the launcher prompts |

### Option D: Encrypted secrets committed to the repository (for example sops or git-crypt)

- Contradicts the intent of IS-4R2S2: real secrets, even encrypted, would be
  embedded in tracked files, and the decryption key becomes a new secret to
  manage.
- Rejected.

## Decision

Adopt **Option A**, with the rules below. Option B remains an approved
upgrade path behind the same loader.

1. **Source.** In every shared environment (staging and production),
   privileged payment secrets reach UAD only as process environment variables
   supplied by the hosting platform's protected secret feature. They are never
   placed in tracked files, container images, command lines, or setup scripts.
   Until a runtime host is chosen, there is no shared environment, and no
   production payment secret is created. If Railway is confirmed, its
   per-service variables are the protected secret feature. Each environment
   (for example `staging` and `production`) gets its own variables. Use the
   platform's value-hiding option (Railway's sealed variables, to be verified
   when the account is set up). The same rules apply to GraphDB
   administrator credentials, which are privileged secrets too. GraphDB is
   reachable only on the platform's private network and is not exposed to
   the public internet.
2. **GitHub.** If a GitHub Actions job ever needs a payment credential (for
   example a sandbox integration test), the credential is stored as a GitHub
   **environment secret** in a dedicated environment such as `payments-sandbox`.
   That environment is limited to protected branches, and each use is
   approved by a required reviewer. Use a repository secret only if
   environments are unavailable. Production payment secrets are never stored
   in GitHub. The GitHub Pages workflow and the `github-pages` environment
   never receive any payment secret, because everything under `site/` is
   published to the public (IS-4R2S1). Workflows must not print secrets or
   pass them to steps from pull requests opened from forks.
3. **Credentials, and how each runtime supplies them.**

   UAD needs these credentials. Secret values are never shown, logged or
   returned.

   | Setting | Secret? | Local, interactive start | Shared environments (Railway staging and production) and CI |
   | --- | --- | --- | --- |
   | `WORKOS_CLIENT_ID` | No (identifier) | Prompted at startup, visible | Injected environment variable |
   | `WORKOS_API_KEY` | **Yes** | Prompted at startup, hidden | Injected environment variable (sealed) |
   | `WORKOS_REDIRECT_URI` | No | Set by the launcher to `http://localhost:4000/auth/callback` | Injected environment variable for that environment's public callback |
   | `WORKOS_COOKIE_PASSWORD` | **Yes** (Fernet key) | Generated fresh at each start unless one is already set; sign-ins end when UAD restarts | Injected environment variable (sealed); must stay the same across restarts and instances so sessions survive |
   | `UAD_PAYMENT_PROVIDER_API_KEY` | **Yes** | Prompted at startup, hidden, once a processor is chosen (rule 5) | Injected environment variable (sealed) |
   | `UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET` | **Yes** | Prompted at startup, hidden, once a processor is chosen | Injected environment variable (sealed) |
   | `UAD_PAYMENT_ENVIRONMENT`, `UAD_PAYMENT_MERCHANT_ACCOUNT_ID` | No | Prompted or defaulted to `sandbox` | Injected environment variable |
   | GraphDB administrator credentials | **Yes** | Not used by UAD today | Injected environment variable, if GraphDB authentication is enabled (names open) |

   **a. Local and interactive mode: prompt at startup (Greg's preference,
   2026-12-10).** On a developer's machine, UAD asks for its credentials when
   it starts and holds them in memory for reuse until it stops. This is the
   existing `run-app-dev.bat` and `run_server.py` behavior, which becomes the
   rule:
   - The **launcher** prompts, never the web application itself. The web
     application must also run where there is no keyboard, and a prompt
     inside a request or inside the test suite would hang.
   - Secret values are typed hidden. Identifiers may be visible.
   - A value already set in the launching window's environment is used
     without a prompt. That allows a deliberate one-off override.
   - Nothing is written to disk, to the registry (`setx`), or to the shell
     history. Values are copied from mSecure, which stays the master record.
   - Rotation means stopping UAD and starting it again with the new value.
   - Production secrets are never entered on a developer machine.

   **b. Shared environments and CI: injected environment variables, no
   prompt.** Railway and GitHub Actions have no console to type into. There,
   the platform's protected variables (rule 1) or a protected GitHub
   environment secret (rule 2) supply each setting when the process starts.
   UAD never waits for input there. A missing setting fails closed (rule 6).

   **c. How UAD tells the two apart.** Only the local launcher prompts.
   Starting the application directly, as Railway does
   (`uvicorn app.main:app`), never prompts. No mode switch is needed.

   **d. Windows Credential Manager is optional, not the default.** If Greg
   wants to skip retyping, the launcher may fill a prompt from Credential
   Manager through the Python `keyring` library (service `uad`, setting name
   as the user name). The lookup order is then: launching environment, then
   the `uad` keyring entry, then the prompt. Shared environments never use
   keyring. Any program running as the same Windows user can read those
   entries, so only test credentials go there. Whether to offer this is an
   open decision; the prompt alone satisfies this rule.

   **e. `.env` is retired for secrets.** No secret is kept in a `.env` file.
   Greg moves anything in the existing `.env` back to mSecure and then removes
   the file or empties it of secrets. The `.gitignore` rules for `.env` and
   `.env.*` stay as a safeguard.

4. **One server-side loader that reads once and holds the values in
   memory.** A single server-side module reads every setting in rule 3 once,
   when the application starts. It keeps them in one in-memory object for the
   life of the process, and the rest of the code asks that object instead of
   reading `os.environ` on each request. The object's printed form hides
   secret values. The same loader builds the payment provider adapter. Route
   handlers, templates, client assets and API responses never receive the
   secret values (IS-4R2S1). A missing required setting is reported at
   startup by name, and the affected operations return 503 (rule 6).
   - **Scrub the environment after reading (Greg, 2026-12-10).** As soon as
     the loader has copied a secret into memory, it removes that secret from
     the process environment (`os.environ`). It does this before the
     application starts any thread, subprocess, worker or request handling.
     After that, nothing that copies or prints the environment can see the
     secret: subprocesses UAD starts, crash reporters, error trackers, and
     debug or diagnostic pages. Identifiers that are not secret (for example
     `WORKOS_CLIENT_ID` and `WORKOS_REDIRECT_URI`) may stay in the
     environment.
   - **Code reads secrets only from the in-memory holder.** No module other
     than the loader reads a secret setting from `os.environ`. Because the
     variable is gone after startup, a stray direct read finds nothing and
     fails closed instead of working by accident.
   - **No core dumps in shared environments.** In staging and production the
     process turns core dumps off at startup (on Linux, a core-file size limit
     of zero), so a crash does not write the process memory, including the
     in-memory secrets, to disk. FastAPI and uvicorn debug modes stay off
     there, so error pages never show settings or memory contents.
   - **Local start without any environment variable (preferred).** Today the
     launcher passes the values to the server process through that process's
     environment, and the scrub removes them once read. The preferred next
     step is for the launcher to start the server inside its own Python
     process and hand the values straight to the loader, so locally the
     secrets never enter any environment at all. This also avoids leaving
     them in the environment of a separate launcher or reloader process.
   - **Limits, stated plainly.**
     - The in-memory copy is still in the process's memory. A full memory
       dump, a debugger, or anyone with administrator or root rights on the
       machine can read it. The rules reduce where secrets are exposed; they
       do not make the process memory secret.
     - On Linux, which Railway runs, `/proc/<pid>/environ` shows the
       environment the process **started** with. Removing a variable from
       `os.environ` does not erase it there. Only the same user or root can
       read that file, so the protection relies on the container running UAD
       alone, as its own user.
     - On Railway the platform injects secrets as environment variables
       (rule 1), so for that brief window at startup they do exist in the
       environment. If Railway offers secret files or another delivery that
       avoids the environment, prefer it; this has not been checked.
     - If the server runs more than one worker process, or with automatic
       reload, each process that loads the application must read and scrub
       for itself, and the parent process that starts the workers still holds
       its own environment. Shared environments run one worker per container
       unless this ADR is revised.
     - Python strings cannot be reliably wiped from memory, so values remain
       in memory until the process ends.
5. **Setting names.** Approved with this ADR on 2026-12-10. They are not yet
   implemented:

   | Setting | Purpose |
   | --- | --- |
   | `UAD_PAYMENT_ENVIRONMENT` | `sandbox` or `production`; selects which credentials are valid |
   | `UAD_PAYMENT_PROVIDER_API_KEY` | Privileged server-side provider credential |
   | `UAD_PAYMENT_NOTIFICATION_SIGNING_SECRET` | Verifies provider notifications |
   | `UAD_PAYMENT_MERCHANT_ACCOUNT_ID` | Expected merchant account (not secret) |

6. **Fail closed.** If a required setting is missing, empty, or inconsistent
   with `UAD_PAYMENT_ENVIRONMENT`, payment operations return HTTP 503 and do
   not fall back to another environment's credentials (IS-4R2S3). Diagnostics
   name the setting, never its value.
7. **Access.**
   - **Operators:** only named individuals listed in the operations record may
     read or change shared-environment secrets. They use platform roles with
     multi-factor authentication. At MVP the list is Greg.
   - **Service identity:** only the UAD runtime of the matching environment
     receives that environment's secrets. In GitHub, that means only the job
     bound to the matching protected environment.
   - **GitHub access:** repository administrators can manage secrets, so the
     list of GitHub administrators is part of the operator list, and they use
     MFA.
   - Test and production secrets are held separately, and no single setting
     contains both.
   - Production secrets are created in the provider's dashboard and entered
     directly into the platform secret store. They are not relayed through
     chat, email, tickets or AI assistants.
8. **Rotation.** Rotation follows a written procedure: add the replacement,
   restart, verify, then revoke the old secret at the provider. Rotation
   evidence records timestamps and identifiers only (IS-4R2S4).

## What This Makes Testable

| Requirement | How it is verified |
| --- | --- |
| Secrets come from the approved mechanism | Pytest: the loader builds the adapter from environment settings only, and ignores tracked files and other environments' settings |
| Local launcher prompts only for missing values, hides secret input, and writes nothing | Pytest with a substituted prompt function and a temporary folder; never uses a real console or real credentials |
| Starting the application directly never prompts | Pytest: importing and starting `app.main` with no settings does not wait for input, and the affected operations return 503 |
| Settings are read once at startup and held in memory | Pytest: after startup, changing or removing an environment variable does not change the value the application uses; the holder's printed form hides secrets |
| Secrets are scrubbed from the environment after reading | Pytest: after startup, `WORKOS_API_KEY`, `WORKOS_COOKIE_PASSWORD` and each secret `UAD_PAYMENT_*` setting are absent from `os.environ`, and a subprocess started by the application does not receive them; the non-secret identifiers may remain |
| Only the loader reads secret settings from the environment | Pytest: a source scan finds no `os.environ` or `os.getenv` read of a secret setting outside the loader module |
| Core dumps are off in shared environments | Pytest (Linux only, skipped on Windows): starting in a shared-environment configuration sets the core-file size limit to zero. Debug mode is off in that configuration |
| Limits on memory dumps and `/proc/<pid>/environ` | **Not verifiable by application tests.** Recorded as accepted risk; checked during the hosting access review (container runs UAD alone, as its own user) |
| Optional keyring fill (only if approved) | Pytest with an in-memory test keyring backend; never touches the real Credential Manager |
| Missing or mismatched settings fail closed | Pytest: payment operations return 503, and the diagnostic contains the setting name but not its value |
| No secrets in tracked files | Pytest (IS-4R2S2, green) |
| GitHub Pages never receives payment secrets | Pytest: `.github/workflows/pages.yaml` references no `secrets.` value and publishes only `site/` |
| Access limited to operators and service identities | **Not verifiable by application tests.** Verified by a recorded access review of the hosting platform: who holds the role, whether MFA is enabled, and which runtimes receive the secrets. A test may check that the review record exists and is current, but not that the platform enforces it. |

## Outstanding Decisions

| Decision | Status |
| --- | --- |
| Approve Option A and the rules above | **Approved (Greg, 2026-12-10)** |
| Prompt at startup for local and interactive use, held in memory (rule 3a, rule 4) | Approved with this ADR (Greg, 2026-12-10) |
| Shared environments and CI use injected environment variables with no prompt (rule 3b) | Approved with this ADR (Greg, 2026-12-10) |
| Scrub secrets from the environment after reading, and turn core dumps off in shared environments (rule 4) | Approved with this ADR (Greg, 2026-12-10) |
| Offer the optional Credential Manager fill in the launcher (rule 3d) | **Follow-up: Greg.** Until decided, the prompt alone is used |
| Start the server inside the launcher process so local values skip the environment (rule 4) | Preferred; follow-up implementation step |
| Whether Railway can deliver secrets without environment variables (for example as files) | Open; check when the account is set up |
| Local cookie password: generate at each start (sign-ins end on restart) or prompt for a saved one | **Follow-up: Greg.** Today it is generated |
| Approve or rename the proposed setting names | Approved with this ADR (Greg, 2026-12-10) |
| Runtime host for the FastAPI application and its secret feature | Leading option: Railway with GraphDB Free in Docker, on DynamicOntology.com; **follow-up: not confirmed (Greg)**. Rules 1 and 3b apply to whichever host is chosen |
| Confirm the selected host's protected-variable feature and private networking for GraphDB | Open; verify once the host is confirmed |
| Cost model under usage-based hosting | Open; see Greg's subscription strategy |
| Whether any CI job needs sandbox payment credentials | Open; if yes, use a protected GitHub environment |
| Whether the GitHub plan supports environment protection rules (required reviewers) for this repository | Verify before relying on rule 2; plan limits for private repositories may apply |
| Where the operator list and access reviews are recorded | Open |
| Rotation procedure details and overlap period for signing secrets | Open; IS-4R2S4 |
| Whether to adopt Option B once hosting is chosen | Deferred |
| Confirm that mSecure has no API or CLI | Open; unverified |
| Move anything in the existing `.env` back to mSecure and retire the file | Greg |

## Consequences

### Benefits

- Stays consistent with how UAD already loads WorkOS credentials, and makes
  the existing local startup prompt the rule.
- Locally, secrets live only in mSecure and in the running process's memory.
- Keeps IS-4 product-neutral while giving IS-4R2S2, S3 and S4 concrete,
  testable rules.
- Fails closed instead of guessing between test and production credentials.

### Responsibilities and Constraints

- Any process that prints its environment, such as crash reporters or debug
  pages, must be disabled or must redact secrets (related to IS-4R3S1). The
  scrub in rule 4 removes secrets from the environment, but a tool started
  before the scrub, or one that reads process memory, is not covered.
- Memory dumps and `/proc/<pid>/environ` remain residual risks (rule 4).
- Access control depends on platform configuration outside this repository.
  It needs operational evidence, not only tests.
- Rotation requires a restart under Option A, and locally it means typing
  the new value at the next start.
- Locally, sign-ins end each time UAD restarts while the cookie password is
  generated per start.

## Implementation and Verification Status

Accepted on 2026-12-10. Accepting it does not configure any secret,
platform, or provider, and it does not change application code. The loader,
scrub, and core-dump rules are not yet implemented; IS-4R2S3, IS-4R2S4 and
the tests listed above will drive that work. Writing it involved no
`.env`, `.pem` or `.key` file and no secret values.
