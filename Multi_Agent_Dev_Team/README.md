# Multi-Agent Dev Team

[전체 프로젝트](../README.md) · [LangGraph 노트북](https://github.com/kjalh/14_Agent/blob/main/06_멀티에이전트.ipynb) · [생성 결과](https://github.com/kjalh/14_Agent/tree/main/output)

사용자의 한 문장 요청을 요구사항, 설계서, Python 코드, 검토 보고서로 바꾸는 개인 프로젝트입니다. LangGraph로 기획팀과 개발팀의 작업 순서와 재검토 조건을 구현했습니다.

## 예시 요청

> 학생 이름과 점수를 등록하고, 전체 목록과 평균 점수, 최고 점수 학생을 조회할 수 있는 프로그램을 만들어 줘.

| 단계 | 생성 파일 | 확인할 내용 |
| --- | --- | --- |
| 기획 | [requirments.md](https://github.com/kjalh/14_Agent/blob/main/output/requirments.md) | 요청한 네 가지 기능이 모두 포함됐는가? |
| 설계 | [design.md](https://github.com/kjalh/14_Agent/blob/main/output/design.md) | 학생 정보를 어떻게 저장하고 기능을 나눴는가? |
| 구현 | [generated_program.py](https://github.com/kjalh/14_Agent/blob/main/output/generated_program.py) | 설계한 함수를 Python으로 어떻게 구현했는가? |
| 검토 | [review.md](https://github.com/kjalh/14_Agent/blob/main/output/review.md) | 승인 여부, 수정 횟수와 검토 근거는 무엇인가? |

## 작업 흐름

```mermaid
flowchart TD
    A[사용자 요청] --> B[상위 감독자]
    B --> C[기획팀 · 요구사항 분석과 설계]
    C --> D[개발팀 · 코드 작성]
    D --> E{검토 통과?}
    E -->|통과| F[승인 상태로 저장]
    E -->|수정 필요| G{수정 횟수 2회 미만?}
    G -->|예| H[피드백 반영]
    H --> D
    G -->|아니요| I[미승인 상태로 저장]
```

검토 에이전트는 **필수 기능, Python 문법, 함수 분리, 예외 처리, 가독성**을 각각 평가합니다. 최초 코드 생성 이후 최대 두 번까지 수정합니다. 끝까지 통과하지 못하면 `rejected_max_revisions`로 기록해 승인된 결과와 구분합니다.

## 실행 방법

1. [원본 노트북](https://github.com/kjalh/14_Agent/blob/main/06_멀티에이전트.ipynb)을 Jupyter에서 엽니다. 여러 실습이 들어 있어 `ProjectState`와 `ReviewResult`를 정의하는 부분을 찾으면 됩니다.
2. 공통 라이브러리와 환경 설정 셀을 실행합니다. 로컬 환경에 `OPENAI_API_KEY`와 사용할 수 있는 모델명 `OPENAI_MODEL`을 설정합니다.
3. 기획팀, 개발팀, 상위 그래프를 정의하는 셀을 순서대로 실행합니다.
4. 학생 성적 관리 예제가 있는 `USER_REQUEST`를 바꾸고 실행합니다. 작업 디렉터리의 `output/`에서 네 파일을 확인합니다.

같은 경로에서 다시 실행하면 이전 결과가 덮어써집니다. 비교할 결과는 별도 폴더에 보관하세요.

## 검토 결과 해석

`approved`는 에이전트의 검토를 통과했다는 뜻입니다. 실제 동작은 빈 학생 목록, 점수 범위 초과, 최고점 동점 같은 입력으로 별도 확인해야 합니다.
