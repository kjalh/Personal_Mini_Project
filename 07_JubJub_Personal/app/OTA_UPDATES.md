# Android OTA 업데이트

EAS 프로젝트 `e51576fe-45e5-44be-85e9-a30979c0f799`의 preview APK는 preview 채널을 구독합니다. OTA를 처음 연결한 APK(앱 버전 1.0.1)를 한 번 설치해야 합니다. 기존 푸시 APK에는 이 설정이 없습니다.

## 배포

app 폴더에서 `$env:EAS_BUILD_PROFILE = 'preview'`를 설정한 뒤 `npm run update:preview -- --message "변경 설명"`으로 배포합니다. 직접 CLI를 사용하는 명령은 다음과 같습니다.

```powershell
$env:EAS_BUILD_PROFILE = 'preview'
npx eas-cli@latest update --channel preview --environment preview --platform android --message "변경 설명"
```

빌드와 OTA 모두 preview 환경을 사용해야 API 주소가 유지됩니다. 현재 API는 로컬 시연 서버이므로 휴대폰에서 서버에 접근할 수 있어야 합니다. OTA는 서버를 배포하지 않습니다. Git push만으로는 OTA가 배포되지 않습니다.

앱은 실행 시 업데이트를 확인하고 백그라운드에서 내려받습니다. 다운로드가 끝난 뒤 다음 실행에 적용합니다. 실행 중 강제 재시작은 하지 않으며 네트워크가 없으면 설치된 번들로 실행됩니다.

## 새 APK가 필요한 변경

runtimeVersion은 appVersion 정책입니다. 네이티브 모듈·Expo SDK·플러그인·Android 권한·Firebase·앱 아이콘 등 네이티브 구성이 달라지면 **app.json의 expo.version을 먼저 증가시키고 새 APK를 빌드**해야 합니다. 새로운 런타임을 사용하는 OTA는 이전 APK에 적용되지 않습니다. JS/화면/이미지 변경만 있을 때는 앱 버전을 유지합니다. APK versionCode는 EAS가 자동 증가시킵니다.

## 확인

EAS의 Android 빌드와 업데이트 양쪽 runtimeVersion이 1.0.1이고 채널이 preview인지 확인합니다. 실제 OTA 적용은 새 APK 설치 후 별도 업데이트를 배포하여 기기에서 확인해야 합니다.

공식 문서: https://docs.expo.dev/eas-update/getting-started/

## 3D classroom map (runtime 1.0.2)

The live classroom view embeds the team Three.js preview in react-native-webview. Web uses a sandboxed iframe. Robot positions, headings, route/plan and map markers use existing API hooks; credentials never enter the document. Past patrol and route editing remain 2D. Rotate by dragging and zoom with a pinch/wheel. A failed renderer falls back to 2D.

A new preview APK is required because WebView is a native dependency. Build with `npx eas-cli@latest build --profile preview --platform android`. Runtime 1.0.2 prevents this update from reaching older 1.0.1 APKs. After changing the original preview or overlay, run `npm run build:classroom3d` to regenerate the offline document.
