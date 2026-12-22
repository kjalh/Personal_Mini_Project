# Personal Mini Projects

음성 처리와 AI 에이전트, 한국어 텍스트 분류, 금융 시계열 예측을 다룬 개인 프로젝트 네 개입니다. 프로젝트 이름을 클릭하면 구현 과정과 실행 방법을 볼 수 있습니다.

## AI 서비스와 에이전트

| 프로젝트 | 구현 내용 | 주요 기술 |
| --- | --- | --- |
| [AI Meeting Assistant](./AI_Meeting_Assistant/) | 회의 음성을 화자별로 받아쓰고 논의 내용과 결정 사항을 요약합니다. | Qwen3-ASR, pyannote, Gradio |
| [Multi-Agent Dev Team](./Multi_Agent_Dev_Team/) | 기획과 개발을 나눠 요구사항, 설계서, Python 코드, 검토 보고서를 생성합니다. | LangGraph, Python |

두 프로젝트의 실행 코드는 각 README에서 원본 저장소로 연결됩니다.

## 모델 학습과 평가

| 프로젝트 | 실험 질문 | 주요 기술 |
| --- | --- | --- |
| [AI Text Detector](./Transformer_AI%20Text%20Detector/) | 한국어 질문에 대한 사람과 ChatGPT의 답변을 얼마나 잘 구분할 수 있을까요? | KLUE RoBERTa, PyTorch |
| [LSTM Stock Prediction](./Finance/LSTM_Finance/) | 60거래일의 가격과 지표로 전날 종가보다 정확한 예측을 할 수 있을까요? | LSTM, PyTorch |

## Directory Structure

```text
Personal_Mini_Project/
├── AI_Meeting_Assistant/            # 화자별 회의록 앱 사용법과 처리 흐름
├── Multi_Agent_Dev_Team/            # 에이전트 협업 구조와 생성 결과
├── Finance/                         # 금융 시계열 분석
│   └── LSTM_Finance/                # S&P 500 종가 예측 노트북과 실험 기록
└── Transformer_AI Text Detector/    # AI 작성 글 판별 노트북과 분석 결과
```
