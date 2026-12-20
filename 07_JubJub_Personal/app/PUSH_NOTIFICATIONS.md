# 휴대폰 푸시 알림

앱을 닫거나 화면을 꺼도 OS가 알림을 표시합니다. Android 설정의 강제 종료나 알림 권한 차단은 예외입니다. Expo Go에서는 원격 푸시가 지원되지 않아 새 APK가 필요합니다.

## 구현

- 실제 기기 빌드에서 로그인 후 Android `robot-alerts` 채널 생성, 권한 요청, Expo 기기 토큰 등록.
- 앱 복귀·토큰 변경 시 재등록. Expo Go·웹·목업에서는 실행하지 않음.
- 로그아웃 전에 등록 해제. 앱 종료 자체는 등록을 해제하지 않음.
- 서버는 오류, 복귀 상태 진입, 순찰 완료·중지·중단, 연결 끊김 알림을 저장하고 푸시 대기열에 추가.
- 동일 상태 반복 보고와 동일 종료 메시지 재전송은 중복 알림을 만들지 않음.
- 푸시는 잠금 화면에 공원·오류 상세를 노출하지 않는 일반 문구와 소리로 표시. 자세한 내용은 앱 알림 목록에서 확인.
- 서버 `EXPO_PUSH_ENABLED=true`이면 서버와 함께 발송 워커가 실행됨. 기존 별도 `send_notification_pushes --watch` 워커는 함께 실행할 필요 없음.

## Android 실제 설정 순서

1. Firebase 프로젝트에서 Android 앱 `app.jubjub.app`을 등록하고 `google-services.json`을 받습니다.
2. `app/.env`의 `GOOGLE_SERVICES_JSON`을 그 파일 경로로 설정합니다. EAS 빌드에는 같은 이름의 file 환경 변수를 설정합니다. 파일과 서비스 계정 키는 Git에 올리지 않습니다.
3. 기존 EAS 프로젝트 `e51576fe-45e5-44be-85e9-a30979c0f799`에 FCM v1 서비스 계정 자격 증명을 등록합니다 (`eas credentials -p android`).
4. `eas build -p android --profile preview`로 APK를 빌드해 실제 휴대폰에 설치합니다. 기존 Expo Go 앱은 새 네이티브 모듈을 포함하지 않습니다.
5. APK에서 로그인하고 알림 권한을 허용합니다. 서버의 `push_tokens`에서 활성 기기 등록을 확인합니다. 토큰 원문은 공유하지 않습니다.
6. 서버 `.env`의 `EXPO_PUSH_ENABLED=true`를 설정하고 서버를 재시작합니다. Expo enhanced push security를 사용하는 경우 `EXPO_PUSH_ACCESS_TOKEN`도 설정합니다.
7. 로봇 오류/복귀/종료 이벤트로 알림이 생성되는지 확인하고, 앱을 닫은 상태·화면을 끈 상태에서 각각 수신합니다. 서버의 발송 티켓·영수증도 확인합니다. 실제 로봇 시연 없이 테스트할 때는 격리 환경을 사용합니다.

FCM 자격 증명·APK 설치·실기 수신 확인 전에는 완료로 간주하지 않습니다. 서버는 항상 실행 중이어야 하며 인터넷 연결이 필요합니다. DB 스키마 변경은 없습니다.

공식 문서: https://docs.expo.dev/push-notifications/push-notifications-setup/
