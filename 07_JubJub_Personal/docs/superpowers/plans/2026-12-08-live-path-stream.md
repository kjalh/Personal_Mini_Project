# Live path streaming implementation plan

> Use superpowers:executing-plans for implementation.

**Goal:** Immediately display robot path updates.
**Architecture:** Authenticated manager WebSocket sends API 4-17 snapshots on robot updates, with bounded notifications and a fresh snapshot on reconnect.
**Tech Stack:** FastAPI, React Native, TypeScript.
**Spec:** User request on 2026-12-08.

## Constraints
Preserve robot JSON protocol, authorization, HTTP endpoint and unrelated changes. Work in current checkout.

## Review focus
Authentication; cross-park access; replanning; reconnect; bounded memory; task completion.

## Tasks
- [x] Write failing server tests for streaming and authentication.
- [x] Implement authorized WebSocket snapshots and bounded notifications.
- [x] Test client receipt, reconnect and cleanup; replace polling subscriptions.
- [x] Run server suite, app suite and typecheck. Document device validation limits.

## Implementation and review

The stream sends an initial API 4-17 snapshot, then updates on robot path messages and task lifecycle changes. Notifications coalesce into a single event per subscriber. Snapshot authentication, DB work and coordinate conversion run in the thread pool. Every snapshot rechecks approval and robot ownership. Connections authenticate in the first frame; malformed authentication and unexpected frames explicitly close the socket.

Map screens subscribe before the robot reports working status, avoiding a delay on the first route. Client disconnect cleanup, token changes and exponential reconnect are implemented without new dependencies. An independent code review found no remaining substantive issues after fixes.

## Validation

- Live-path server tests: 10 passed, including replanning, trail updates, reconnect snapshots, task completion, foreign ownership, malformed/invalid authentication and bounded notifications.
- App tests: 55 passed; the existing `SLAM origin is a separate labeled marker at the map start even without a robot` test fails. Its canvas, configuration, coordinate helpers and test are unchanged.
- App typecheck is blocked by existing DecisionDetailScreen.tsx and DecisionLogScreen.tsx errors (missing decision API/types/navigation exports and theme/icon mismatches). No errors were reported in changed files.
- Changed app files pass ESLint and Prettier; changed server Python files pass Ruff lint and formatting. Full server formatting also reports an existing R2.md code block discrepancy.
- Full server test run initially: 351 passed, 12 skipped, six logbook setup errors from temporary-directory permissions, and one fixture race in an existing live-path test. The fixture race was corrected by waiting for the robot's acknowledgement before accessing the shared test session.
- The six temporary-directory errors affect logbook_test.py: test_start_run_saves_running_run, test_add_step_numbers_steps_from_zero_and_saves_them, test_add_step_numbers_each_run_separately, test_finish_run_marks_done, test_fail_run_after_db_error_keeps_run_and_earlier_steps, test_fail_run_discards_unsaved_changes_of_caller. A workspace-local basetemp had the same permission failure, including pytest cleanup.
- Final server verification: all other tests passed (352 passed, 12 skipped); the six logbook tests also passed when rerun with sandbox escalation for temporary-directory access. Total: 358 passed, 12 skipped. The task-created temporary directory was removed.
- Tests disable scheduler, agent and Expo delivery background workers through process environment variables. No live robot commands or external notifications are sent.
- Real robot/device testing and deployment remain outside this local implementation. The robot must transmit replanned patrol_route messages for replans to appear.
