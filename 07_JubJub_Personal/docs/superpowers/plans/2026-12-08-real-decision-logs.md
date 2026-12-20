# Real decision logs implementation plan

> Use superpowers:executing-plans for implementation.

**Goal:** Remove decision log mock data and display real API 9-2/9-3 records through home, list and detail.
**Architecture:** Use authenticated GET /logs with type/limit and GET /logs/{run_id}. Align types and screens with agent runs and ordered steps. Keep other mock resources unchanged. No server API changes.
**Tech Stack:** React Native, TypeScript, existing API client and navigation.
**Spec:** User approved implementation after review on 2026-12-08; Confluence API 9-2/9-3, page 10911745 v13.

## Constraints
- No fake decision records, including when the API URL is missing or requests fail.
- Server decision types: report, reorder, proposal. Status: running, done, failed.
- Preserve server order and limit (1-100). Do not simulate complete date history by filtering a limited result set.
- DecisionDetail includes steps with seq, stepType, title, reason, tool, input, output and createdAt.
- Preserve unrelated dirty changes, including earlier live-path work. Work in the current checkout.

## Review focus
Authenticated requests; API errors versus empty records; unavailable API configuration; ordered step display; navigation and running status refresh.

## Tasks
- [x] Add failing tests for actual authenticated list/detail requests, absent URL and error propagation, and real step rendering.
- [x] Remove mock decisions; align types, API calls and hooks with server.
- [x] Replace obsolete list/detail content; connect home and navigation; show loading/error/empty states and manual refresh.
- [x] Run app tests, typecheck and changed-file lint/format checks; independently review changes.

## Implementation notes

Deleted api/mock/decisions.ts and removed the decision API mock branch entirely. Missing API_URL now rejects with live_api_required. Client uses the existing authenticated request function. List/detail response types match server schemas and preserve input/output objects.

Home cards and More open registered root stack screens. The list shows up to 100 latest real records with server type filters; unsupported mock photo/date/order UI is removed. Detail renders actual steps, reasons, tools, input and output. Empty, loading and failure states are separate, with retry and pull-to-refresh. Lists reload every 10 seconds and details every 5 seconds.

Existing decision screen files had been ignored by the root ROS logs/ pattern. Added a narrow exception for app/src/screens/logs/ so the implemented screens are deliverable source files.

## Verification

- Four new tests were observed failing on the prior mock implementation, then passed: real authenticated list/detail requests and step payload, missing server URL, empty/error responses, and step rendering.
- Full app suite: 59 passed, one pre-existing failure: `SLAM origin is a separate labeled marker at the map start even without a robot` in classroomCanvas.test.cjs. Its canvas and coordinate code are unchanged.
- Full app TypeScript check passes, including the previously inconsistent decision screens.
- Changed application files pass ESLint and Prettier.
- Independent review found no blocking issues. Minor known consideration: polling continues for mounted but unfocused screens, including completed detail records.
- No server code changed in this task. Remote deployment and real-device testing were not performed. These are server agent execution logs, not raw robot event messages.
