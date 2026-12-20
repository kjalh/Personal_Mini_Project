# EAS Update Implementation Plan

**Goal:** 기존 Android 시연 앱을 EAS Update preview 채널에 연결한다.

**Architecture:** 기존 EAS 프로젝트를 유지하고 expo-updates 기본 실행 시 검사·다음 실행 적용 방식을 사용한다. runtimeVersion은 appVersion 정책이며 네이티브 변경 시 expo.version을 반드시 증가시킨다. Git 자동 배포는 추가하지 않는다.

**Tech Stack:** Expo SDK 58, EAS Build, EAS Update.

- [x] expo-updates 설치와 업데이트 URL, preview/production 채널, runtimeVersion 설정.
- [x] preview 환경을 사용하는 배포 명령 및 네이티브 버전 변경 기준 문서화.
- [x] 앱 테스트, Expo 설정 검사, 배포 번들 검증. 전체 47개 중 46개 통과; 최신 dev의 지도 시작점 문구 변경과 기존 테스트 불일치 1개. 푸시 회귀 5개 통과. OTA Android 번들 export 및 서버 응답 검증 성공.
- [x] 민감 자료 제외를 확인하고 preview Android APK 빌드. 빌드 64680349-9529-479d-bbc4-2ff09ec32b93 FINISHED, versionCode 4. APK ZIP 검사 및 OTA URL/runtime 1.0.1/preview 메타데이터 포함 확인.
- [x] 동일 preview 환경으로 초기 Android OTA 배포, 빌드/runtime/channel 일치 확인. 업데이트 그룹 deeda210-c1ec-4ea2-a5fe-e06b7a157d75. Android 업데이트 프로토콜 응답 200 및 배포 ID/런타임 확인.
- [ ] 새 APK 링크 제공. 사용자가 설치한 뒤 OTA 실기 적용을 확인한다.
