@echo off
setlocal
cd /d "%~dp0" || exit /b 2
rem Fixed selection from the IT-99R4S4 regression.
echo Running IT-98, IT-99 through Rule 4, and IS-8 Rule 2 with synthetic WorkOS settings.
call save-test-workos-values.bat ^
  ".\tests\test_it_98_r1_s1_bind_checkout_to_one_environment.py" ^
  ".\tests\test_it_98_r1_s2_reject_inconsistent_provider_evidence.py" ^
  ".\tests\test_it_98_r1_s3_prevent_live_traffic_during_automated_regression.py" ^
  ".\tests\test_it_98_r2_s1_fail_closed_without_disrupting_unrelated_work.py" ^
  ".\tests\test_it_98_r2_s2_keep_credentials_private_across_rotation.py" ^
  ".\tests\test_it_98_r3_s1_receive_a_verified_paid_checkout_event.py" ^
  ".\tests\test_it_98_r3_s2_reject_invalid_notifications.py" ^
  ".\tests\test_it_98_r3_s3_wait_for_confirmed_funds_on_delayed_payment.py" ^
  ".\tests\test_it_98_r3_s4_recover_from_a_failed_receipt_write.py" ^
  ".\tests\test_it_98_r4_s1_match_the_live_catalog_to_the_server.py" ^
  ".\tests\test_it_98_r4_s2_block_an_unsafe_sale.py" ^
  ".\tests\test_it_98_r4_s3_reject_a_mismatched_capture.py" ^
  ".\tests\test_it_98_r5_s1_recover_a_checkout_request_after_a_lost_response.py" ^
  ".\tests\test_it_98_r5_s2_apply_one_capture_once.py" ^
  ".\tests\test_it_98_r5_s3_distinguish_separate_purchase_intentions.py" ^
  ".\tests\test_it_98_r6_s1_recover_a_missed_notification_with_graphdb_unavailable.py" ^
  ".\tests\test_it_98_r6_s2_reconcile_a_refund_against_the_original_purchase.py" ^
  ".\tests\test_it_98_r6_s3_verify_paid_validation_consumption.py" ^
  ".\tests\test_it_98_r6_s4_reconcile_settlement_separately_from_entitlement.py" ^
  ".\tests\test_it_98_r6_s5_separate_sandbox_results_from_production_evidence.py" ^
  ".\tests\test_it_98_r7_s1_suspend_new_checkout_only.py" ^
  ".\tests\test_it_98_r7_s2_settle_in_flight_activity_during_suspension.py" ^
  ".\tests\test_it_98_r7_s3_prevent_unsafe_resumption.py" ^
  ".\tests\test_it_98_r7_s4_resume_after_authorized_review.py" ^
  ".\tests\test_it_99_r1_s1_route_by_complete_path_segment.py" ^
  ".\tests\test_it_99_r1_s2_keep_application_navigation_under_the_correct_base.py" ^
  ".\tests\test_it_99_r1_s3_upgrade_insecure_navigation_before_authentication.py" ^
  ".\tests\test_it_99_r1_s4_protect_unrelated_website_routes.py" ^
  ".\tests\test_it_99_r1_s5_verify_public_routing_to_the_intended_railway_service.py" ^
  ".\tests\test_it_99_r2_s1_verify_distinct_persistent_stores.py" ^
  ".\tests\test_it_99_r2_s2_stop_before_opening_an_unsafe_data_target.py" ^
  ".\tests\test_it_99_r2_s3_separate_records_even_when_identifiers_coincide.py" ^
  ".\tests\test_it_99_r2_s4_restrict_qa_data_to_synthetic_fixtures.py" ^
  ".\tests\test_it_99_r2_s5_persist_each_railway_environment_independently.py" ^
  ".\tests\test_it_99_r3_s1_complete_sign_in_with_the_registered_callback.py" ^
  ".\tests\test_it_99_r3_s2_reject_an_invalid_authentication_context.py" ^
  ".\tests\test_it_99_r3_s3_end_only_the_intended_session.py" ^
  ".\tests\test_it_99_r4_s1_generate_checkout_destinations_from_trusted_configuration.py" ^
  ".\tests\test_it_99_r4_s2_deliver_signed_events_directly_to_the_intended_listener.py" ^
  ".\tests\test_it_99_r4_s3_refuse_cross_environment_notification_delivery.py" ^
  ".\tests\test_it_99_r4_s4_prevent_real_charges_from_qa.py" ^
  ".\tests\information-security-tests\test_is_8_r2_s1_use_the_credentials_that_were_supplied_at_startup.py" ^
  ".\tests\information-security-tests\test_is_8_r2_s2_remove_secret_credentials_from_the_process_environment_after_reading_them.py" ^
  ".\tests\information-security-tests\test_is_8_r2_s3_read_secret_credentials_only_through_the_settings_loader.py" ^
  ".\tests\information-security-tests\test_is_8_r2_s4_keep_secret_values_hidden_when_settings_are_displayed.py" ^
  -v --tb=short
set "result=%errorlevel%"
echo Regression exit code: %result%
exit /b %result%
