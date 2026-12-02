This is a **proposed standard for future use**. 
We will **not restructure UAD now**.

```text
features/
    product/
        IT-66-validation-cycle.feature
    qa/
        QA-01-prepare-test-run.feature
        QA-02-capture-evidence.feature
        QA-03-clean-up-test-run.feature
    environment/
        ENV-01-verify-environment-readiness.feature
        ENV-02-promote-release-to-certification.feature
        ENV-03-promote-release-to-production.feature

tests/
    product/
        test_it_66_br2_s1_submit_report.py
    qa/
        # Only automated tests deliberately eligible for pytest.
        test_qa_01_s1_verify_test_preparation.py
    environment/
        test_env_01_s1_verify_environment_readiness.py

lqas/
    product/
        lqas_it_66_br2_s1_submit_report.md
    qa/
        lqas_qa_01_s1_prepare_test_run.md
        lqas_qa_02_s1_capture_evidence.md
        lqas_qa_03_s1_clean_up_test_run.md
    environment/
        lqas_env_01_s1_verify_environment_readiness.md
        lqas_env_02_s1_promote_release_to_certification.md
        lqas_env_03_s1_promote_release_to_production.md
    support/
        product/
            lqas_setup_validation_run.py
            lqas_teardown_validation_run.py
        qa/
            lqas_capture_evidence.py
        environment/
            lqas_check_environment_readiness.py

qa/
    runners/
        run_product_tests.py
        run_qa_tests.py
        run_environment_tests.py
    procedures/
        run_automated_tests.md
    references/
        testing-credentials-source.md
        test-data-catalog.md

test-results/
    <run-id>/
        run-manifest.json
        automated/
        manual/
        evidence/
```

| Convention | Meaning |
|---|---|
| `features/product/` | Required product behavior |
| `features/qa/` | Required test preparation, evidence capture, and cleanup behavior |
| `features/environment/` | Environment readiness and release progression through development → certification → production |
| `test_*.py` | Automated tests intentionally eligible for pytest collection |
| `lqas_*.md` | Manual test procedures |
| `lqas_*.py` | Support scripts explicitly invoked by manual test procedures |
| `run_*.py` | Automated-test launchers |
| Shared scenario ID | Links a feature scenario to its automated tests and manual procedures |

The files under `tests/qa/` **test QA support behavior automatically**; they are not the setup or teardown scripts themselves. Manual support scripts remain under `lqas/support/` with the `lqas_` prefix.

Automated and manual coverage are added where justified. **The parallel folders do not require every scenario to have both.** Product implementation folders remain governed by the application’s architecture.

**Files changed: None.**