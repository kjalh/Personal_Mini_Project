# Patrol Path Implementation Plan

**Goal:** Implement the backend contract in `patrol-path-handoff.md`.
**Architecture:** Buffer status positions per task in one server process, persist alongside task termination, and expose park-scoped history APIs. App UI remains out of scope.
**Tech Stack:** FastAPI, SQLAlchemy, Alembic, pytest/SQLite.
**Spec:** `patrol-path-handoff.md` (user supplied and requested for implementation).

## Constraints and decisions
- Use 0.5 m spacing, maximum 5000 points, UTC reception timestamps and KST day boundaries.
- Persist a separate DOCUMENT column and enable PostgreSQL RLS.
- Clear buffers only after successful outer transaction commit; preserve on rollback.
- Existing protocol calls robot errors `error`; hook that branch.
- Existing unrelated app/OTA changes remain untouched. Work directly in the shared workspace for review; no shared DB migration execution.

## Tasks
- [x] Add failing SQLite integration tests for status filtering, all termination branches, rollback/retry, point limits and anchors.
- [x] Add PatrolPath model and migration 0019, settings and buffer service; hook task termination.
- [x] Add typed `/patrols` and `/patrols/{task_id}/path` APIs with park isolation and lightweight aggregate listing.
- [x] Verify KST boundaries, missing paths, future dates, running/missed tasks and marker output.
- [x] Run server test suite, lint and offline migration SQL verification; document deployment and process limitations.

## Verification
- Initial new integration tests failed because PatrolPath and history endpoints did not exist; passed after implementation.
- Full suite: **279 passed, 12 skipped**. External push and scheduler disabled during tests. Windows sandbox rejects pytest's mode-0700 temporary directories, so the test runner used mode-0777 temporary directories outside the repository; no production or test source changes for this workaround.
- Ruff check and formatting passed; PostgreSQL offline DDL, SQLite model comparison/defaults/cascade/drop verified. Alembic head is `20261204_0019`.
- Independent code review: no critical or important findings.
- Shared DB migration not executed. Deployment instructions: `server/PATROL_PATHS.md`.
