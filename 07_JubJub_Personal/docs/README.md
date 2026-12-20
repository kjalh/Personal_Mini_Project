# 설계와 현장 시험 기록

[줍줍 홈](../README.md) · [문서 목록](../docs/README.md)

프로젝트를 처음 보는 사람은 [전체 작동 흐름](../README.md)부터, 특정 문제를 추적할 때는 아래 기록부터 확인하세요.

| 궁금한 내용 | 문서 |
|---|---|
| 투명 물체의 집기 지점은 어떻게 개선했나? | [집기 지점 변화](design/grasp-surface-evolution.md) |
| 주행과 수거가 중단된 이유는 무엇이었나? | [12월 14일 현장 실패 분석](design/2026-12-14-field-failures.md) |
| 분리배출 시험은 무엇을 재현하나? | [로봇 실행 안내](../robot/README.md) · [#676 재현 코드](../robot/src/jubjub_robot/test/test_center676.py) |
| 실내 지도와 경로는 어떻게 전달했나? | [실내 지도](../app/assets/classroom-demo/room-04-plan.png) · [순찰 경로 저장과 조회](../server/PATROL_PATHS.md) |
| 어떤 단위 시험을 계획했나? | [로봇 테스트 계획](planning/robot-unit-test-plan.md) |
| 승인부터 순찰까지 어떤 기능을 설계했나? | [가입 승인](plans/2026-11-13-park-approval.md) · [순찰 설정](plans/2026-11-13-patrol-settings.md) |

## 분야별 안내

- **서비스 운영** — [앱](../app/README.md), [웹](../web/README.md), [서버](../server/README.md), [연결 시뮬레이터](../robot/simulator/README.md)
- **모델과 로봇** — [비전 처리](../robot/src/jubjub_robot/jubjub_robot/trash_detector.py), [라벨](../data/README.md), [실험](../experiments/README.md), [로봇](../robot/README.md)
- **협업** — [팀원별 자료](../members/README.md), [기여 가이드](../CONTRIBUTING.md), [개발 계획](superpowers/plans/)

설계 문서와 회의록은 작성 당시의 결정을 담고 있습니다. 현재 실행 방법은 각 모듈 README에서 확인합니다.
