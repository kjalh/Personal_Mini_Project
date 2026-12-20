# Indoor classroom map

Specification: `../indoor-classroom-map.md`.

## Active assets

- `assets/classroom-demo/room-04-plan.png` (active since 2026-12-09): flat plan drawn from the team's annotations on the 4x room_04 SLAM image. Outer blue line = inner wall faces x [0.27, 6.67], y [-0.67, 7.73], except the left wall, moved out to x = -0.3 so the fixed SLAM start (0, 0) and station 26 sit 0.3 m inside on the floor; inner blue boxes = desk rows (desks toward the board, chairs behind); small lower-right box = teacher desk; a desk-colored box at x [0.30, 1.46], y [0.39, 1.06]. It covers the full SLAM extent at 200 px/m, so `imageRegistration` is identity (one tile). Room exterior is transparent. The 3D preview of the same layout is `../Claude outputs/room_04_3d_preview.html`.
- The two classroom PNGs below are kept but no longer displayed.
- `assets/classroom-demo/classroom-no-lockers.png`: active edited classroom image with the lower-left locker removed and replaced with floor; the original is retained separately.
- `assets/classroom-demo/classroom-original.png`: restored original generated classroom image, copied byte-for-byte from its generation source. The original PNG remains byte-for-byte unchanged. Display-time rectangular registration aligns the inner walls, locker front and desk row centers to room_04. Coordinate bounds, tap editing and robot positioning are unchanged. Furniture remains illustrative rather than a surveyed drawing.
- `assets/classroom-demo/floorplan.svg`: measured reference drawing retained for coordinate QA only; not displayed by the app.
- `assets/classroom-demo/room-04-slam-reference.png`: original annotated 4x SLAM reference, retained for visual QA only; never drawn by the app.
- Room interior: x [-0.63, 7.46], y [-0.71, 7.95]. Four desk rows at y 5.74, 4.29, 2.84, 1.39; 4 seats on the left, 5 on the right.
- `scripts/build-classroom-floorplan.py`: rebuilds the SVG from the specified measured coordinates.

## App

Catalog 2324 uses the indoor map. Other parks retain their existing maps. Optional Expo flags remain in `.env.example`.

`ClassroomCanvas` displays the original image through shared-edge SVG tiles with contain/meet letterboxing; slight tile overlap prevents antialiasing seams. Registration lives in `config/classroomDemo.ts` and `utils/classroomImageRegistration.ts`. Source inner wall corners (110, 78) and (1085, 1237) map to canvas (56, 111) and (865, 977). The locker front x=205 maps to x=108, placing the fixed SLAM start x=119 on the floor in front. All geographic markers use the existing `toBoundsRatio`; taps use the existing `fromBoundsRatio` after excluding letterboxing. There is no app-side SLAM/geographic transform or manual image offset.

The route editor accepts a tap inside the room and opens the existing point-name sheet. Outside-room taps are rejected. The original route save APIs are unchanged. Robot markers use server lat/lng; heading uses yaw. Recent 100 detections for the selected robot are drawn in red. Offline robots retain their last position in gray. No map controls or SLAM overlay are displayed.

## Data setup

`server/.venv/Scripts/python.exe app/scripts/configure-classroom-demo.py` checks readiness.
Add `--apply` to back up and update only the approved demo park/catalog. It refuses active robot tasks and active points outside the measured room. It sets the full-canvas bounds, measured-room area, origin and 10 m east anchors, and preserves saved point/station SLAM positions. It does not create tables, columns or API fields. Local backups under `data/db-backups` must be retained and never committed.

The geographic frame is virtual; it is a carrier for SLAM meters, not surveyed GPS. Keep the same room_04 SLAM map throughout the demo. If the robot rebuilds its SLAM map, update the plan, artwork and data frame together.

Current demo data: station 26 is at SLAM (0, 0). This was a database-only coordinate update with a local backup, not a schema change. Route connector lines are hidden on the classroom map; point markers and tap editing remain available.

## Checks

- `node --test --test-isolation=none tests/classroomCoordinates.test.cjs tests/classroomCanvas.test.cjs tests/classroomDemo.test.cjs`
- Center maps to (3.685, 3.585) m; origin maps to (0, 0).
- Data setup verifies saved SLAM coordinates are preserved within 1e-6 m.
