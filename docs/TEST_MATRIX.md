# Test matrix

This maps each test requirement in the project brief to the automated tests that prove it.

**Markers:**

- *(docker)*: the test runs real sandbox containers.
- *(llm)*: the test makes real, paid OpenAI calls.

**Running the suite:** use `scripts/run_tests_in_docker.ps1` (or `.sh`). Plain `pytest` works where local Python isn't blocked. The latest full run gave **311 passed** for offline and Docker tests, plus the live tests.

| # | Requirement | Where it's proven |
|---|---|---|
| 1 | Valid CSV upload | `test_data_loader.py::test_valid_csv_upload`, `test_semicolon_and_bom_and_cp1252`; `test_ui.py::test_upload_valid_and_invalid_csv` |
| 2 | Invalid CSV upload | `test_data_loader.py::test_invalid_csv_rejected` (wrong type, binary, malformed, duplicate headers), `test_size_limit`, `test_row_limit`; `test_security_hardening.py::test_hostile_headers_rejected` |
| 3 | Empty dataset | `test_data_loader.py::test_empty_dataset_rejected` (empty, whitespace, headers with no rows) |
| 4 | Missing columns | `test_data_loader.py::test_missing_sales_columns_require_clarification`, `test_non_sales_dataset_has_no_schema`; `test_workflow.py::test_planner_clarification_stops_before_coding`; *(llm)* `test_agents.py::test_planner_live_asks_for_clarification_on_missing_columns` |
| 5 | Missing values | `test_data_loader.py::test_missing_values_and_duplicates_reported`, `test_revenue_fraction_discount` (missing discount treated as 0 or dropped) |
| 6 | Duplicate records | `test_data_loader.py::test_missing_values_and_duplicates_reported`, `test_sample_dataset_quality` |
| 7 | Date parsing | `test_data_loader.py::test_date_format_detection` (ISO, day-first, month-first, **ambiguous**, datetime), `test_ambiguous_dates_flagged_in_profile`, `test_non_date_text_not_detected_as_date` |
| 8 | Revenue calculation | `test_data_loader.py::test_revenue_fraction_discount`, `test_revenue_percent_discount_normalised`, `test_revenue_percent_string_discount`, `test_discount_format_detection`, `test_ambiguous_discount_blocks_revenue`, `test_revenue_matches_independent_calc_on_sample` |
| 9 | Python code execution | *(docker)* `test_executor.py::test_reference_script_runs_and_numbers_are_correct` (numbers checked against an independent calculation), `test_executor_agent_end_to_end_in_docker` |
| 10 | Execution error handling | *(docker)* `test_executor.py::test_execution_error_captured`, `test_timeout_kills_container`, `test_memory_limit_enforced`; `test_executor_runtime_error_returns_traceback`, `test_executor_validation_failure_skips_sandbox`, `test_executor_contract_violation_is_failure` |
| 11 | Automatic code correction | `test_workflow.py::test_self_correction_loop_offline`; *(docker)* `test_self_correction_in_real_sandbox`, `test_demo_fault_injection_really_fails_first_attempt`; *(llm)* `test_workflow.py::test_live_self_correction_demo`, `test_agents.py::test_coder_live_repairs_reported_error`; `demo/self_correction_demo.py` |
| 12 | Reviewer approval | `test_workflow_review.py::test_reviewer_approval_produces_grounded_final_answer`; `test_reviewer.py::test_parse_review_approved`, `test_verdict_line_approved`; *(llm)* `test_reviewer_live_approves_correct_analysis` |
| 13 | Reviewer rejection | `test_workflow_review.py::test_reviewer_feedback_goes_back_to_coder`, `test_not_approved_text_is_not_an_approval`, `test_approval_overridden_when_automated_checks_fail`; *(llm)* `test_reviewer.py::test_reviewer_live_rejects_wrong_revenue_formula` |
| 14 | Maximum message termination | `test_workflow.py::test_message_cap_not_exceeded_with_nested_team`; `test_workflow_review.py::test_endless_feedback_stops_at_message_cap` |
| 15 | Maximum execution attempts | `test_workflow.py::test_max_execution_attempts_stops_run`; `test_executor.py::test_executor_max_attempts` |
| 16 | Human approval | `test_human_approval.py::test_human_approves`, `test_human_change_request_resumes_same_team`, `test_human_cancel_stops`, `test_gate_never_opens_without_reviewer_approval`, `test_revision_that_is_not_reapproved_is_not_approved`; `test_app_integration.py::test_question_runs_in_background_and_human_approves`, `test_request_changes_and_follow_up_through_ui` |
| 17 | Follow-up questions | `test_human_approval.py::test_follow_up_reuses_team_and_starts_with_planner`, `test_follow_up_includes_previous_answers`; `test_app_integration.py::test_request_changes_and_follow_up_through_ui`; *(llm)* `test_live_change_request_and_follow_up`, `test_app_integration.py::test_live_app_end_to_end` |
| 18 | Chart generation | *(docker)* `test_outputs.py::test_house_style_applied_in_sandbox`; `test_reviewer.py::test_executor_report_contains_chart_metadata_and_checks`, `test_left_aligned_title_is_detected`, `test_invalid_bar_label_format_caught_in_sandbox`; `test_checks_fail_on_missing_chart_labels`; *(llm)* `test_outputs.py::test_live_sales_analysis_outputs` (all four standard charts) |
| 19 | Analysis script reproducibility | *(docker)* `test_executor.py::test_analysis_is_reproducible`; `test_outputs.py::test_reproducibility_pass_for_deterministic_script`, `test_reproducibility_fail_detected_for_nondeterministic_script`; `test_human_approval_produces_report_and_repro_check` |
| 20 | Docker sandbox security | *(docker)* `test_security.py` (no network or DNS, read-only filesystem, uid 10001, no capabilities, no-new-privileges, no secrets in the environment, process limit, symlink escape); `test_executor.py::test_containers_are_cleaned_up`; `test_security_hardening.py::test_output_flood_is_stopped`; static validation: `test_security.py::test_dangerous_code_rejected` (30 cases) |

## Also covered

- **PDF report:** `test_outputs.py`. Checks its contents, the Unicode fonts, markup escaping, and that it's only produced after approval.
- **Security hardening:** `test_security_hardening.py`. Covers:
  - secret redaction, including a provider-masked key in errors;
  - the API key never being written to any output file;
  - markdown exfiltration, in unit tests and in the UI;
  - prompt-injection handling of dataset values;
  - the invisible-character ("Trojan Source") guard;
  - `.dockerignore`;
  - the login gate and the rate limit.
- **Background runner:** `test_app_integration.py`. Covers the concurrency cap, the approval timeout, thread shutdown and leak checks.
- **Grounding of final-answer numbers:** `test_reviewer.py::test_grounding_*`.
