# CGV 용산 IMAX 듄: 파트 3 좌석 감시

2026년 12월 19일 **10:05 또는 13:10**, 일반 1명, **F~J열 16~29번**을 감시하는 Mac용 Python + Selenium 프로그램입니다.

두 회차를 0.5~1.2초 사이 무작위 간격으로 전환하므로 각 회차를 약 2초마다 확인합니다. 목표 좌석이 미니 좌석도에서 흰색일 때만 `선택 → 좌석 클릭 → 선택완료 → 금액 표시 결제하기 → 확인 창의 결제하기`를 진행합니다. CGV 결제수단 화면(`/mpy/main`)에서 멈추며 **실제 결제는 직접** 해야 합니다.

## 시작과 중지

Mac에 Chrome과 Python 3.10 이상이 필요합니다. Finder에서 `start.command`를 더블클릭하면 첫 실행 시 가상환경과 Selenium을 설치하고 감시를 시작합니다. 열린 별도 Chrome 창에서 CGV에 직접 로그인하세요. 로그인 정보는 로컬 `chrome-profile`에만 저장되며 Git에는 포함되지 않습니다.

- 시작: `start.command` 더블클릭
- 중지: `stop.command` 더블클릭
- 상태 확인: `watch.log`의 마지막 줄 확인

터미널 명령을 선호한다면 저장소 폴더에서 다음을 실행할 수도 있습니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python start.py
.venv/bin/python stop.py
```

`start.py`는 이미 실행 중이면 두 번째 감시를 시작하지 않습니다. `stop.py`는 감시만 중지하고 Chrome 창은 열어 둡니다. 감시하려면 Mac이 켜져 있고 잠들지 않아야 합니다. 재부팅 후에는 다시 시작해야 합니다.

## 비용과 주의 사항

실행 중 OpenAI API나 Codex를 호출하지 않으므로 **AI 토큰은 사용하지 않습니다**. Selenium이 로컬 Chrome으로 CGV 화면을 확인합니다. CGV 로그인이나 사이트 화면이 바뀌면 감시가 멈추거나 실패할 수 있습니다. 임시 선점은 무기한 유지되지 않으므로 알림을 받으면 바로 결제하세요.

## Windows

Python 3.15 (최신 안정판 3.15.3) 설치 후 `start.bat` 더블클릭으로 시작, `stop.bat`으로 중지합니다. 좌석 확보 시 비프음 + 팝업 창으로 알립니다.

- 회차 전환 간격: 0.5~1.2초 무작위 (`SWITCH_INTERVAL_RANGE`)
- 목표 좌석이 흰색이 되면 `좌석 클릭 → 선택완료 → 결제하기 → 결제하기`를 브라우저 안에서 한 번에 실행합니다(`FAST_GRAB_JS`). 각 버튼이 나타나는 즉시 누르며, 단계별 소요 시간(ms)이 `watch.log`에 남습니다.
