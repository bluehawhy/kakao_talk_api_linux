# 여러줄 Qt Windows CI 산출물 추가 검수 — 2026-12-28 / e60cd18

- 소스 `e60cd18926d00713bda3ba79a4cbd60283f40332`, 기능 브랜치 push. 이전 소스 회귀와 native x64 compile 기록은 [소스 보고서](test_2026-12-28_e60cd18.md).
- GitHub Actions run [52243379186](https://github.com/bluehawhy/kakao_talk_api_linux/actions/runs/52243379186), actual Windows default job conclusion SUCCESS.
- SDK 설치, 새 MSVC x64 configure, C++ build, CTest, windeployqt runtime packaging, upload-artifact 전 단계 SUCCESS. 사용자 지정 빌드 dispatch는 요청하지 않았다.
- Artifact ID `18029451608`, name `KakaoDesktop-win-x64`, outer archive 21,118,265 bytes.
- 기존 backend `verify_package`로 outer manifest의 source exact `e60cd18`, default basename/request_id, inner SHA-256/ZIP 안전성/CRC/PE64/Qt 필수 DLL+TLS를 확인했다.

| 항목 | 검증 값 |
| --- | --- |
| Portable 내장 ZIP | `KakaoDesktop-win-x64.zip` |
| ZIP bytes | 21,154,667 |
| ZIP SHA256 | `7343b7b9c7af138da8b63c5150bcbfe7f20a0f55ff8d28c9cd17ba6a187180c3` |
| 실파일 | `KakaoDesktop/KakaoDesktop.exe` 209,408 bytes |
| 파일/디렉터리 엔트리 | 20, Qt6Core/Gui/Widgets/Network 및 qwindows, qschannel TLS 확인 |

Windows용 최신 Qt 앱 package 빌드 및 검증 PASS. 압축 해제 후 EXE와 제공된 DLL을 함께 사용한다. 실제 Windows 기기 실행/운영 카카오 multiline draft 작성은 미검수이며, 기존 운영 부트스트랩 승인 ZIP을 자동 변경하지 않았다. 코드가 설치된 운영 kakao-desktop API와 실제 native writer 제공이 필요하다.
