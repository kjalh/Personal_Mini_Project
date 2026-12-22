# AI Meeting Assistant

[전체 프로젝트](../README.md) · [Gradio 화면](https://github.com/kjalh/14_Agent/blob/main/07_meeting_app.py) · [음성 처리 코드](https://github.com/kjalh/14_Agent/blob/main/meeting_backend.py)

회의 녹음에서 **누가 언제 무엇을 말했는지** 확인하고, 발언을 바탕으로 논의 내용과 결정 사항을 정리하는 개인 프로젝트입니다.

## 사용 흐름

1. **화자 관리**에서 이름과 5~15초 분량의 음성을 등록합니다. 등록한 음성 정보는 로컬 SQLite 파일에 저장됩니다.
2. 실시간 회의를 시작하거나 **파일 회의록**에서 녹음 파일을 올리고 **전사 시작**을 누릅니다.
3. 파일 모드에서는 시간대별로 화자와 발언을 확인한 뒤 **LLM 회의록 생성**을 누릅니다. 전체 요약, 주요 논의, 최종 결정 사항, 후속 조치가 표시됩니다.

## 처리 구조

```mermaid
flowchart TD
    A[회의 녹음] --> B[발화 구간 분리]
    B --> C[pyannote 화자 구분]
    D[(등록 음성 정보)] --> C
    B --> E[Qwen3-ASR 받아쓰기]
    C --> F[시간과 화자가 표시된 전사록]
    E --> F
    F --> G[Gradio에서 전사록 확인]
    G --> H[사용자가 요약 요청]
    H --> I[OpenAI 회의록 생성]
```

## 전사와 요약을 분리한 이유

파일을 처리할 때 요약까지 한 번에 요청하면 LLM 호출이 실패했을 때 이미 끝난 받아쓰기 결과도 확인하기 어렵습니다. 파일 모드에서는 전사 결과를 먼저 화면에 표시하고 요약을 별도 버튼으로 분리했습니다. API 키가 없어도 전사 내용을 먼저 확인할 수 있습니다.

요약 요청에는 의견과 합의를 구분하고, 결정된 내용이 없으면 ‘확정된 결정 사항 없음’으로 적도록 지시합니다. 실제 합의 여부는 원문과 대조해야 합니다.

## 로컬 실행

이 폴더에는 프로젝트 설명을 두고, 원본 코드는 [14_Agent](https://github.com/kjalh/14_Agent)에 유지했습니다. 위에 연결한 두 Python 파일을 같은 폴더에 저장한 뒤 가상 환경에서 실행합니다.

```bash
python -m pip install gradio pandas numpy librosa sounddevice soundfile torch python-dotenv langchain-openai pyannote.audio qwen-asr silero-vad
```

| 환경 변수 | 용도 |
| --- | --- |
| `HF_TOKEN` | Hugging Face에서 pyannote의 [화자 분리](https://huggingface.co/pyannote/speaker-diarization-community-1)와 [음성 임베딩](https://huggingface.co/pyannote/embedding) 모델을 불러올 때 사용 |
| `OPENAI_API_KEY` | 전사록을 요약할 때 사용 |
| `ASR_MODEL_PATH` | 기본 음성 인식 모델은 `Qwen/Qwen3-ASR-1.7B` |
| `ASR_LANGUAGE` | 기본 언어는 `Korean` |

모델 접근 권한을 확인하고 환경 변수를 설정한 뒤 아래 명령을 실행합니다.

```bash
python 07_meeting_app.py
```

브라우저에서 [로컬 앱](http://127.0.0.1:7860)을 엽니다. 처음 실행할 때 모델 다운로드 시간이 필요합니다.

> 요약을 요청하면 전사록이 OpenAI API로 전송됩니다. 공유 가능한 음성으로 테스트하고, 실제 녹음과 화자 정보가 담긴 `speakers.db`, API 키는 공개 저장소에 올리지 마세요.
