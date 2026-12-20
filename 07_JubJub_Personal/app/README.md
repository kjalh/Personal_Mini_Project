# 공원 관리자 앱

[줍줍 홈](../README.md) · [문서 목록](../docs/README.md)

공원 관리자가 순찰 지점을 편집하고 로봇의 카메라와 경로를 보며 수거 결과를 확인하는 Expo 앱입니다. 휴대폰과 웹에서 같은 React Native 화면을 사용합니다.

[코드 규칙](CONVENTIONS.md) · [총관리자 웹](../web/README.md) · [서버 연결](../server/README.md)

## 처음 실행하기

### 1. 준비물

- [Node.js](https://nodejs.org/) **22.13 이상** (LTS 24 권장). `node -v`로 확인해요.
- [VS Code](https://code.visualstudio.com/) + 확장 **Prettier**, **ESLint**
- 휴대폰에서 볼 거라면 **Expo Go** 앱 (App Store / Play 스토어)

### 2. 저장소 루트에서 설치

```bash
cd app
npm install
```

`npm install`이 끝나면 커밋 전 자동 검사(husky)도 함께 설치돼요.

### 3. 환경 변수 (선택)

`EXPO_PUBLIC_API_URL`이 비어 있으면 목업 데이터로 화면이 떠요.

판단 로그(9-2·9-3)는 목업을 사용하지 않아요. 서버 주소와 로그인한 관리자 계정이 필요하고,
홈의 ‘에이전트가 방금 한 일 → 더보기’에서 `GET /logs` 목록을, 항목을 누르면
`GET /logs/{run_id}`의 실제 실행 단계와 이유·입력·결과를 봐요. 목록은 10초마다,
상세는 5초마다 다시 불러오며 당겨서 새로고침할 수도 있어요. 서버 기록이 없으면
빈 상태, 연결 실패 시 오류와 재시도 버튼을 보여줘요. 이 기록은 로봇 메시지 원문이 아니라
서버 에이전트의 실행 기록(agent_runs·agent_steps)이에요.
실제 로그인·공원 검색·승인 신청·순찰 저장을 사용하려면 `.env.example`을 `.env`로 복사하고 주소를 넣어요.

```bash
cp .env.example .env
```

같은 PC의 웹 브라우저는 `EXPO_PUBLIC_API_URL=http://localhost:8000`, 휴대폰은 `localhost` 대신 PC의 Wi-Fi IPv4 주소를 사용해요. 환경변수 변경 후 Expo를 재시작하세요.
웹은 네이버 지도 인증값 없이 Leaflet · OpenStreetMap 실제 지도를 사용해요. 공원 선택 시 해당 위치와 경계를 표시하며, 지도 확대·축소와 꾹 누르기(또는 마우스 오른쪽 버튼)로 지점을 설정할 수 있어요. 지도 타일을 불러오려면 인터넷 연결이 필요해요.

### 4. 실행

```bash
npm start
```

- 휴대폰: 터미널에 뜬 QR 코드를 Expo Go(안드로이드) 또는 카메라 앱(iOS)으로 찍어요. 컴퓨터와 같은 Wi-Fi여야 해요.
- 앱 화면을 웹 브라우저에서 개발·확인할 때: 터미널에서 `w`를 누르거나 `npm run web`. 총관리자 웹은 별도 [web/](../web/README.md) 프로젝트예요.
- 이 앱은 하위관리자 전용이에요. 총관리자 계정으로 로그인하면 “총관리자는 웹페이지에서 로그인해 주세요”를 안내하며 관리자 화면으로 진입하지 않아요.
- 실제 서버: 회원가입 정보 → 공원 검색·지정 → 가입 신청 제출 → 총관리자 승인 → 로그인 → 최초 순찰 설정 5단계 → 홈 순서예요.
- 계정 정보와 담당 공원을 한 번에 제출하며 승인 전에는 로그인 토큰이 발급되지 않아요. 로그인 시 승인 대기·반려 안내를 확인할 수 있어요.
- 순찰 설정은 서버 저장에 성공한 뒤에만 완료로 표시해요. 승인된 공원 변경은 총관리자에게 요청해야 해요.
- 목업: 기존 데모 로그인은 홈으로 이동해요. 새로 가입한 계정은 담당 공원과 함께 가입 승인 대기 상태를 유지하며 자동 승인하지 않아요. 실제 승인 과정은 서버 연결 후 확인하세요.
- [관리자 승인과 로봇 배정](../server/ADMIN.md)을 마친 계정으로 접속하면 담당 로봇을 확인할 수 있습니다.

## PC 분할 시연

`app/`에서 다음 명령을 실행한 뒤 [분할 화면](http://localhost:8090/?demo=split)을 엽니다.

```bash
npx expo start --web --port 8090
```

왼쪽에서 로그인하고 **지도 → 모니터링**을 선택합니다. 오른쪽에서 순찰 경로와 위치를 확인합니다. 두 화면이 서로 다른 로봇을 가리키지 않는지 이름부터 대조하세요. 연결이 끊긴 뒤 남아 있는 마지막 위치와 영상은 현재 상태를 보장하지 않습니다.

| 증상                        | 먼저 확인할 곳                                                                          |
| --------------------------- | --------------------------------------------------------------------------------------- |
| 로그인되지만 로봇이 없음    | 총관리자의 공원 승인과 로봇 할당                                                        |
| 위치는 보이지만 영상이 멈춤 | [카메라 패널](src/screens/map/RobotCameraPanel.tsx)과 서버의 `debug-frame` 연결         |
| 단독 화면만 정상            | [분할 화면 진입 코드](src/screens/demo/DemoEntry.web.tsx), 8090에서의 로그인과 API 주소 |

## Android 설치용 빌드

Expo 프로젝트 권한과 EAS 로그인이 필요합니다. [빌드 프로필](eas.json)에서 `preview`는 내부 배포용 APK, `preview-arm64`는 [앱 설정](app.config.ts)에서 arm64-v8a만 선택하는 프로필입니다. 대상 기기에 맞는 명령 하나를 실행합니다.

```bash
npx eas-cli build --platform android --profile preview
npx eas-cli build --platform android --profile preview-arm64
```

빌드 환경의 `EXPO_PUBLIC_API_URL`에는 휴대폰에서 접근할 수 있는 서버 주소를 넣습니다. 휴대폰에서 `localhost`는 휴대폰 자체를 가리킵니다.

## 자주 쓰는 명령

| 명령               | 하는 일                                   |
| ------------------ | ----------------------------------------- |
| `npm start`        | 개발 서버 실행 (QR 코드)                  |
| `npm run web`      | 웹 브라우저로 실행                        |
| `npm test`         | 승인 흐름·순찰 저장 회귀 테스트           |
| `npm run check`    | 린트 + 타입 검사 + 포맷 검사 (PR 전에 꼭) |
| `npm run lint:fix` | 고칠 수 있는 린트 문제 자동 수정          |
| `npm run format`   | 전체 파일 포맷                            |

## 폴더 한눈에 보기

```
app/
├─ App.tsx          글꼴 불러오기, 내비게이션 시작
├─ assets/icons/    Figma에서 내려받은 SVG 아이콘
├─ src/
│  ├─ api/          서버 통신 + 목업 (mock/)
│  ├─ components/   공통 UI (Text, Button, Card, Header, StatusBadge …)
│  ├─ hooks/        데이터 훅
│  ├─ navigation/   화면 이동
│  ├─ screens/      화면
│  ├─ theme/        디자인 토큰 (Figma 변수)
│  └─ utils/        포맷 함수
├─ eslint.config.js · .prettierrc.json   코드 검사·포맷 설정
└─ .husky/pre-commit                    커밋 전 자동 검사
```

## 문제가 생기면

- **커밋이 막혀요**: husky가 린트 에러를 찾은 거예요. 터미널 메시지의 파일·줄을 고친 뒤 다시 커밋해요.
- **저장해도 포맷이 안 돼요**: VS Code에 Prettier·ESLint 확장이 설치됐는지, 레포 최상위 폴더를 열었는지 확인해요.
- **휴대폰에서 연결이 안 돼요**: 같은 Wi-Fi인지 확인하고, 안 되면 `npx expo start --tunnel`을 써요.
- **이상하게 동작해요**: `npx expo start -c`로 캐시를 지우고 다시 실행해요.
