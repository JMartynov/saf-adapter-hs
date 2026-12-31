# Threats and what protects against them

This page shows for each threat which control exists and which test proves it. It does not repeat how a control works: the
linked files do. "No test" means that nobody has proved it here; "accepted" means that the program does not protect
against it. `tests/unit/test_threats.py` checks that every named file and test exists.
The general threats are in the [core](https://github.com/JMartynov/support-agent-core/blob/main/docs/threats.md).

On 2026-12-30 the main protections of each line with a test were taken out, one at a time, and at least one test named in
that line failed. Where two protections cover the same case, it may fail only when both are missing. A part
of a line that no named test covers has not been tried. A new line needs the same trial.

| Who | What can happen | What protects | Test |
| --- | --- | --- | --- |
| A person, with a key of the wrong account | Tickets of real customers are read | `test_account_id`: HubSpot names the account before the first request; the setup refuses everything but a test account | `tests/unit/test_account_guard.py::test_another_account_is_never_read_or_written`, `tests/unit/test_setup.py::test_any_other_account_is_asked_nothing_else` |
| A wrong setting | A test writes into a real portal | Only listed test portals; every step checks the portal again | `tests/emulator/test_sim_backend.py::test_tc_05_03_production_portal_is_refused`, `tests/emulator/test_sim_backend.py::test_tc_05_03_every_step_checks_the_portal` |
| A wrong setting | A reply goes to a real customer | Test portal **and** listed test recipient | `tests/emulator/test_portal_allowed_for_replies.py::test_r3_no_live_reply_to_anybody_else_on_a_test_portal`, `tests/emulator/test_portal_allowed_for_replies.py::test_r3_no_live_reply_without_a_proven_test_portal` |
| The model, through the MCP server | It uses the token for sending | The server does not start with that token | `tests/emulator/test_question_to_reply.py::test_the_server_does_not_start_with_the_sending_token` |
| The model, with the normal token | It sends or changes tickets, because the token has too many rights in HubSpot | No tool does it. HubSpot refuses it only if the token lacks the right: `scripts/smoke.py rights` shows it. On our test portal sending is refused, **changing a ticket is not** | `tests/live/test_smoke_rights.py::test_any_other_answer_is_no_pass`, `tests/emulator/test_replies_through_mcp.py::test_h07_tc_80_prepare_approve_and_send_across_processes` |
| A program that uses the connector | It changes a ticket field with the normal token and without an approval | The old method for it refuses to apply and sends nothing; only an approved change is carried out | `tests/emulator/test_write_refusals.py::test_no_field_is_changed_without_an_approval_and_nothing_is_sent` |
| A changed or false address | The token goes to another host | Only HubSpot's own hosts; a redirect elsewhere is refused | `tests/emulator/test_attachment_downloads.py::test_a_redirect_elsewhere_is_refused`, `tests/emulator/test_attachment_downloads.py::test_the_key_goes_to_the_api_only` |
| Somebody who can set the environment of the program | Every request with the token goes through their proxy | Proxies of the environment are not used | `tests/emulator/test_total_time_limit.py::test_every_live_client_has_the_limit_and_ignores_a_proxy` |
| A slow or broken server or network | A request never ends, or a slow write is sent twice | A total time limit; a write that reaches it is unclear and never repeated | `tests/emulator/test_total_time_limit.py::test_a_slow_answer_ends_at_the_limit`, `tests/emulator/test_total_time_limit.py::test_a_slow_answer_to_a_write_is_unclear_and_the_write_is_sent_once` |
| A connection that breaks while a write is sent | The write counts as "not sent" and goes out a second time | Only errors before the first byte are "not sent"; every other one is unclear and looked up | `tests/emulator/test_write_not_sent.py::test_every_other_error_is_unclear`, `tests/emulator/test_write_not_sent.py::test_a_real_refused_connection_and_a_real_broken_one` |
| Anybody who reads the log | They see the token | It is never logged | `tests/emulator/test_adapter.py::test_live_client_never_logs_the_token` |
| A colleague or a merge, while the reply waits | The reply goes to another person | The recipient is compared again when sending; a change of the ticket or a new message stops it until right before that | `tests/emulator/test_customer_replies.py::test_h07_tc_67_changed_recipient`, `tests/emulator/test_customer_replies.py::test_h07_tc_64_version_race_on_the_last_check` |
