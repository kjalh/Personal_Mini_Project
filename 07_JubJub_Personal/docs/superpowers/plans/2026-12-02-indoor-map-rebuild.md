# Indoor classroom map rebuild

User-approved specification: `indoor-classroom-map.md`.

1. Replace the approximate photo alignment with an SVG covering the full 9.75 x 10.95 m SLAM extent. Use the measured room, desk, locker and door coordinates in the specification.
2. Replace app-specific SLAM/geographic transforms with existing `fromBoundsRatio` / `toBoundsRatio`. Support tap editing, geographic robot/detection markers, and letterboxing.
3. Back up affected demo data locally. Update only catalog 2324 and its approved park: exact bounds, interior area, origin and 10 m east anchors. Preserve saved SLAM point/station positions and reject updates during active tasks. No server code/API/schema changes.
4. Remove obsolete classroom assets, generator and calibration code after checking references. Keep the source specification and current SLAM reference image.
5. Run coordinate, boundary, rendering and API tests; inspect the actual editor UI and test an unsaved tap. Verify the saved center resolves to (3.685, 3.585) and origin resolves to (0, 0).

## Result

- Implemented the shared indoor map in the map tab, route editor, route setup and station management. The image uses full-canvas bounds; tapping and robot/detection markers use the existing geographic ratio helpers.
- Demo catalog/park data applied after backing up under `data/db-backups/classroom-20261202T060351339846Z.json`. Saved SLAM positions preserved. Server code, API and schema unchanged.
- Removed 18 superseded assets/code/data/plan files plus 5 obsolete classroom logs. Kept the original specification, current SVG, SLAM reference and data backups.
- 12 focused tests, changed-source ESLint and formatting checks passed. Live DB center/origin and outside-wall 422 checks passed. SVG visually inspected in Chrome. Web export artifacts generated; the export process was interrupted after generation because it did not exit.
- Full app checks still fail on the unchanged home battery expectation and existing decision-log TypeScript errors. The live app returned to login during development; final authenticated screen verification remains pending. Tap handling and boundary rejection were exercised through the actual shared component with isolated fixtures.
