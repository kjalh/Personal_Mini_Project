# 줍줍 기여 가이드

[프로젝트 소개](README.md) · [팀원별 작업 공간](members/README.md)

## 이름 규칙
- 폴더, 파일 이름은 **영어 소문자**로 짓습니다. 문서 내용은 한국어로 써도 됩니다.
- 폴더와 일반 파일: `kebab-case` (예: `trash-classes.md`)
- Python 파일: `snake_case` (예: `trash_detector.py`)
- 회의록: `docs/meetings/YYYY-MM-DD.md`

## 브랜치
```
main      항상 동작하는 안정 버전 (직접 push 금지)
 └─ dev   기능을 합치는 통합 브랜치 (직접 push 금지)
     └─ feature/<영역>-<내용>   예) feature/vision-yolo-train, feature/robot-gripper
     └─ members/<본인 폴더>     예) members/hur-wan  (개인 폴더 작업용)
```
1. `dev`에서 작업 브랜치를 만들어 작업합니다.
2. 작업이 끝나면 `dev`로 PR을 올립니다.
   - 공용 폴더를 바꿨다면 팀원 1명 이상에게 리뷰를 받은 뒤 머지합니다.
   - 본인 개인 폴더만 바꿨다면 리뷰 없이 바로 머지해도 됩니다.
3. 발표나 시연 전처럼 안정된 시점에 `dev`를 `main`으로 머지합니다.

## 개인 폴더 보호
- `members/<이름>/`은 **본인만** 수정할 수 있습니다. 폴더 주인은 [.github/CODEOWNERS](.github/CODEOWNERS)에 적혀 있습니다.
- PR을 올리면 `member-folder-guard` 검사가 자동으로 돌아갑니다. 남의 개인 폴더를 건드린 PR은 실패하고 머지할 수 없습니다.
- 공용 폴더(`docs/`, `robot/`, `experiments/`, `app/` 등)는 누구나 수정할 수 있습니다.
- 새 팀원 폴더를 만들 때는 먼저 CODEOWNERS에 한 줄을 추가하는 PR을 머지합니다.

## 커밋 메시지
```
type(scope): 내용
```
- type: `feat`(기능), `fix`(버그 수정), `docs`(문서), `refactor`(구조 개선), `test`(테스트), `chore`(설정, 기타)
- scope: `robot`, `vision`, `app`, `server`, `docs`, `members`
- 예) `feat(vision): 페트병/캔 분류 모델 학습 스크립트 추가`

## 올리지 않는 것
원본 이미지, 학습 결과 압축 파일, 모델 가중치(`*.pt`, `*.onnx`, `*.engine`), 비밀번호와 API 키(`.env`)는 커밋하지 않습니다. `.gitignore`에 등록되어 있습니다.


## PR에 남길 내용

- 변경한 기능과 재현 순서, 확인한 플랫폼을 적습니다.
- 로봇 시험은 PC 테스트와 실기 결과를 나눠 기록합니다. 수거와 배출은 각각 집계합니다.
- 올리기 전에 `git diff --cached --stat`으로 토큰, 개인 설정, 녹화 원본이 포함되지 않았는지 확인합니다.
- 최종 통합 때 팀원별 커밋을 유지하려면 GitHub에서 **Create a merge commit**을 선택합니다.
