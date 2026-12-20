# Nav2 /plan integration through func_jubjub

**Goal:** Show the robot current Nav2 path instead of the full patrol waypoint loop.
**Source:** User identified func_jubjub on heeseung branch. Imported only its 7 files at members/lee-heeseung/test/2026-12-07/func_jubjub, byte-for-byte from origin/heeseung commit b2bb0c116. Other branches/local changes preserved.

## Final architecture
The real client already subscribes to ROS /plan and sends changed paths as patrol_plan, at most once per second. The earlier jubjub_robot relay draft was removed, restoring that unrelated client to its prior contents.

Server accepts patrol_plan with the existing validated patrol path payload and keeps a separate plan cache. HTTP and WebSocket live-path snapshots include plan alongside unchanged route and trail. App live map displays the Nav2 plan alongside the full patrol route, following the user's later request to show both. Full patrol route is gray dashed, using the robot's route when available and the saved station/waypoint loop otherwise; live plan is a colored solid line. Empty plans clear only the live plan. Live trail stays hidden. The current robot position and heading are visible without its name label, following the user clarification. Past patrol display remains unchanged.

## Implementation
- [x] Import func_jubjub only, preserving current branch and dirty files.
- [x] Write failing real-client-envelope, server plan and map-source regression tests.
- [x] Accept and cache patrol_plan; add plan to snapshots; switch both maps to plan.
- [x] Run complete checks and independent review.
- [x] Confirm running server and publish preview OTA.

## Deployment limits
Imported robot files are unchanged; no robot movement or remote robot installation is performed. The physical robot must run the func_jubjub version that sends patrol_plan. This is a server/app compatibility fix for that existing sender.

## Verification

- All 7 imported files compared byte-for-byte with origin/heeseung b2bb0c116.
- Complete server suite: 361 passed, 12 skipped (workers disabled through command environment; temporary-directory access required sandbox escalation).
- Live path suite: 13 passed, including the actual imported transport envelope, independent plan/route handling, late message rejection, clearing and immediate WebSocket delivery.
- App map tests: 4 passed; full app suite 63 passed and one pre-existing failure (`SLAM origin is a separate labeled marker at the map start even without a robot`). Full TypeScript check, changed-file ESLint/Prettier and changed Python Ruff checks passed.
- Fixed a test fixture race by copying the task ID before the receiving thread expires the shared SQLite test session.
- Independent reviewer found no substantive issues in this compatibility fix.
- Running local server /health returned 200 with db=ok after code reload. Real robot/app device behavior has not been directly observed.
- Published Android preview runtime 1.0.1 update group e24a1371-38aa-4cf4-9256-b47ba8229a83: https://expo.dev/accounts/baesungwook/projects/jubjub/updates/e24a1371-38aa-4cf4-9256-b47ba8229a83 .
