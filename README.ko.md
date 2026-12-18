# Local Model Control (lmc)

[English](README.md) · **한국어**

Mac Studio(M5 Ultra, 통합 메모리 512 GiB)에서 [Hermes Agent](https://hermes-agent.nousresearch.com)가 로컬 AI 모델(LLM·이미지·영상·STT·화자분리)을 올리기 **직전에** 메모리 예약을 확인하고, 조건을 만족할 때만 실행하는 안전장치입니다. `lmc` 자체는 상주 프로세스(데몬)가 없습니다. 각 실행 경로가 `lmc`를 호출하면 판단한 뒤 모델을 `exec`합니다. 오래 떠 있는 것은 모델 서버 자신과 `scripts/on_demand.py`뿐입니다. `on_demand.py`는 예약을 잡지 않는 작은 포트 대기 프로그램으로, 요청이 오면 `lmc`를 거쳐 모델을 띄웁니다.

## 동작

```
lmc run <프로필> -- <명령...>
```

1. `~/.hermes/local-ai/lmc.lock`을 잡고(동시 요청은 한 건씩 판단) 원장 `lmc-ledger.json`에서 끝난 항목을 지웁니다. 항목은 PID와 프로세스 시작 시각이 같은 부팅 안에서 일치하는 동안 유지됩니다.
2. 점유 = 원장 항목 예약 + 원장에 없지만 실행 중인 모델 프로세스(`lmc` 밖에서 띄운 것)의 예약. 꺼진 모델은 예약을 잡지 않고, 다시 켤 때 승인을 받습니다. `llm_slot` 프로필은 한 번에 하나만 뜹니다.
3. `점유 + 새 예약 ≤ cap_gib` **이고** 커널 가용 메모리 `≥ 점유 + 새 예약 + min_free_gib`이면 승인합니다. 먼저 승인된 모델이 아직 메모리를 할당하지 않았을 수 있어 기존 예약을 전액 반영합니다. 승인되면 원장에 기록하고 명령을 `exec`합니다(PID 유지). 거부는 **exit 75**이며 stderr에 부족량(`short N GiB`)과 내릴 후보(PID·프로필·포트·예약·현재 사용량)를 씁니다. 대기열은 없습니다.

| 명령 | 용도 |
|---|---|
| `lmc run PROFILE -- CMD...` | 승인 후 실행, 또는 이유와 함께 exit 75 |
| `lmc status` | 상한, 예약 합계, 실행 중인 모델, 가용 메모리 |
| `lmc stop PID... [--force]` | 사용자가 고른 모델만 종료 (아래 참조) |
| `lmc measure -- CMD...` / `lmc measure --pid PID [초]` | `reserve_gib`를 정하기 위한 피크 메모리 측정 |

결정 기록은 `~/.hermes/local-ai/lmc.log`에 남습니다. 실행은 `/usr/bin/python3 -I lmc.py ...` (Python 3.9 표준 라이브러리만 사용).

## 메모리가 부족할 때 (사용자가 내릴 모델 선택)

8081(Splash의 Qwen4)과 8090(Cohere Transcribe 2 STT)은 기본으로 떠 있습니다. 8082(llama.cpp의 Qwen4 Heretic, ADT용)는 첫 요청 때 뜨고, 진행 중인 요청 없이 20분이 지나면 내려갑니다(`scripts/on_demand.py`). 기동이 거부되면 HTTP 503과 lmc의 이유를 돌려줍니다. 다른 모델이 거부되면 Hermes는 부족량과 후보를 보여 주고, 사용자가 고른 것만(복수 선택 가능) 내린 뒤 다시 시도합니다. 사용자의 선택 없이 내리지 않습니다.

- `lmc stop`은 모델 프로세스만 종료합니다(SIGTERM, 최대 60초 대기). 모델이 아닌 PID는 거부합니다.
- 사용 중이면 거부합니다(exit 75). llama-server는 `/slots`, Splash는 `/status`, STT 서버는 `/status`의 busy로 확인하고, 상태를 알 수 없으면 사용 중으로 봅니다. 일회성 작업(mflux, 일회성 `transcribe-cli` 등)은 항상 거부합니다. `--force`는 상태와 관계없이 SIGTERM을 보내므로, 사용자가 작업 중단을 승인했을 때만 씁니다.
- LTX(수동 종료와 20분 유휴 종료)는 백엔드의 `POST /api/system/shutdown-if-idle`로 내립니다. 백엔드가 진행·대기 중인 생성, Assistant 작업, 다운로드(IC-LoRA 포함)를 확인하고, 로컬·LAN의 새 작업 접수를 닫은 뒤 종료합니다. 이 엔드포인트는 원본 LTX Desktop에 없으므로 [`patches/ltx-desktop-guarded-idle-shutdown.patch`](patches/ltx-desktop-guarded-idle-shutdown.patch)를 적용해야 합니다(LTX Desktop `2ab055b` 기준, Apache-2.0). 패치가 없으면 `lmc stop`은 `--force` 없이는 LTX를 거부하고, 유휴 종료는 LTX를 내리지 않습니다.
- 내린 상주 서버는 자동으로 다시 뜨지 않습니다(`KeepAlive` 꺼짐). 다시 켜기: `launchctl kickstart gui/$(id -u)/com.hermes.local-qwen4` (8081), `.../com.hermes.local-stt` (8090). 다시 켤 때도 `lmc` 승인을 거칩니다. 8081이 꺼져 있으면 jev-router의 로컬 위임(`local-qwen4`)은 실패합니다. 8090이 꺼져 있으면 STT는 파일마다 일회성 `lmc run stt -- transcribe-cli`로 처리됩니다.
- 8082는 다시 켤 필요가 없습니다. 워커(`lmc status`에서 포트 18082)를 `lmc stop`으로 내려도 다음 요청 때 다시 뜨며, 그 사이 메모리만 비워 둡니다. `com.hermes.local-heretic`은 포트 대기 프로그램을 실행하며, 재기동은 `launchctl kickstart -k gui/$(id -u)/com.hermes.local-heretic`입니다.

## 구성

| 경로 | 역할 |
|---|---|
| `lmc.py` | 승인, 상태, 종료, 측정 |
| `profiles.json` | 상한, `llm_slot`, 프로필별 예약(GiB)과 프로세스 식별 규칙 |
| `shims/` | Hermes mflux 이미지 플러그인용 실행 진입점 (`image_gen.mflux.bin_dir`, `ming_python`) |
| `scripts/serve-qwen4.sh` | 8081 진입점 (LaunchAgent `com.hermes.local-qwen4`), `serve-splash.sh` 실행. `--llama-cpp`는 llama.cpp로 수동 복구할 때 사용 |
| `scripts/serve-splash.sh` | 8081 Splash 1.8.1, DFlash2 드래프트, 한국어 PEFT LoRA, 컨텍스트 1,000,000토큰, `lmc run splash-qwen4` |
| `scripts/serve-heretic.sh` | 8082 llama.cpp Qwen4 Heretic, 이미지·영상 입력 (LaunchAgent `com.hermes.local-heretic`). 8082에는 `on_demand.py`가 뜨고, 요청 시 `serve-heretic.sh worker`(`lmc run heretic-qwen4`, 내부 18082)를 띄움 |
| `scripts/on_demand.py` | 포트를 잡고 첫 요청에 워커 기동(동시 요청도 1회), 진행 중 요청이 없고 `/slots` 유휴로 `--idle`초 지나면 종료. `/health`로는 깨우지 않음 |
| `scripts/llm-switch.sh` | 8081 llama.cpp 모델 교체, 실패 시 복원 (llama.cpp 경로 전용) |
| `scripts/ltx-backend.sh` | LTX 백엔드 start/status/stop (`media-run.sh` → `lmc run ltx`, 종료는 `lmc stop`) |
| `scripts/media-run.sh` | LTX 실행 중 jev-router가 로컬 위임을 피하도록 `media-busy` 파일 관리 |
| `scripts/ltx-idle-stop.sh` | LaunchAgent `com.hermes.ltx-idle-stop`, 120초마다 실행. 20분 유휴 시 백엔드에 안전 종료 요청 |
| `patches/` | 안전 종료용 LTX Desktop 백엔드 패치 |
| `scripts/stt_server.py` | 8090 상주 STT. transcribe.cpp 모델 하나를 올려 두고(Python 바인딩, `build-shared` dylib) 요청을 한 건씩 처리. `GET /status`의 busy로 `lmc stop`이 작업 중 종료를 거부 (LaunchAgent `com.hermes.local-stt`, `lmc run stt-server`). 공유 라이브러리 필요: transcribe.cpp에서 `cmake -B build-shared -DCMAKE_BUILD_TYPE=Release -DTRANSCRIBE_BUILD_SHARED=ON -DTRANSCRIBE_BUILD_TESTS=OFF -DTRANSCRIBE_BUILD_EXAMPLES=OFF && cmake --build build-shared -j` (`build/`의 CLI 빌드는 그대로 둠) |
| `scripts/stt_client.py` | PLAUD·Hermes 음성 메시지의 STT 진입점. 8090을 쓰고, 꺼져 있으면 일회성 `lmc run stt -- transcribe-cli`. 출력은 transcribe-cli 형식 |
| `tests/` | `/usr/bin/python3 -I -m unittest discover -s tests` (27개) |

이 Mac의 호출 경로: 위 스크립트, mflux shim, `minimax-video` 플러그인(`lmc run ltx`), PLAUD 플러그인의 로컬 STT(`stt_client.py`, `nemotron-diar`), Hermes 음성 메시지 STT 명령 공급자(`stt.provider: cohere`: ffmpeg로 16 kHz 모노 WAV 변환 후 `stt_client.py -l ko -o {output_path}`), STT·화자분리 스킬 지시.

## 예약값

예약 = max(커널 가용 메모리 감소, wired 증가, 런타임 자체 피크) × 1.15~1.2. 작업을 단독으로 실행해 측정합니다. 프로세스 RSS+footprint는 MLX/Metal에서 2~3배 부풀어 쓰지 않습니다.

| 프로필 | GiB | 근거 |
|---|---|---|
| `splash-qwen4` (8081, llm_slot) | 80 | Splash `--max-memory 72G`에 여유를 더함. 최대 부하 피크 미측정 |
| `qwen4` (llama.cpp 복구 경로, llm_slot) | 80 | ctx 524,288: 16.2만 토큰 입력 처리 중 wired +33.8 GiB. ctx 1,000,000에서 90만 토큰 입력 시 footprint 피크 26.3 GiB였으나, 이미 로드된 서버에서 잰 값이라 전체 비용이 아님 |
| `heretic-qwen4` (8082) | 80 | 미측정 잠정값 (같은 모델 크기, ctx 262,144 + mmproj 0.9 GB) |
| `splash` | 80 | 그 밖의 Splash 서버, 잠정값 |
| `ltx` (MiniMax 영상도 사용) | 160 | 540p·1080p 5초: footprint 18.6·20.5 GiB (macOS는 가중치를 디스크에서 스트리밍). 2160p·20초·50fps는 미측정이라 여유를 둠 |
| `qwen-image` / `qwen-edit` | 64 / 68 | 1024²에서 MLX 피크 56.8 / 58.8 GB |
| `z-image` / `fibo2-edit` / `ming` | 32 / 28 / 30 | MLX 피크 25.8 / 17.9 GB, Ming wired +24.2 GiB |
| `stt` / `nemotron-diar` | 8 / 4 | 30분 음성에서 wired +3.1 / +0.4 GiB |
| `stt-server` (8090) | 8 | 상주. 29분 음성에서 가용 메모리 -5.1 GiB, wired +1.3 GiB (측정 구간에 일회성 CLI 실행 포함) |
| `diarize` (pyannote, CPU) | 12 | 30분 음성에서 프로세스 RSS 피크 3.7 GiB |
| `llama-other` | 200 | 그 밖의 llama-server, 미측정 보수값 |

`cap_gib` 384, `min_free_gib` 32. 측정 기간 2026-12-12 ~ 12-18.

## 한계

- 위 경로로 띄운 모델만 로드 전에 막습니다. 그 밖에서 띄운 모델(예: Finder에서 연 LTX Desktop 앱)은 막지 못하고 다음 검사 때 집계만 됩니다.
- PLAUD와 Hermes 음성 메시지의 STT는 항상 `stt_client.py`(상주 서버 또는 `lmc run stt`)를 거칩니다. 에이전트가 직접 실행하는 STT·화자분리는 스킬이 `stt_client.py`나 `lmc run`을 쓰라고 지시하는 것에 의존하며, 강제되지 않습니다.
- 유휴 종료 뒤 8082의 첫 요청은 모델 로드를 기다립니다(파일 캐시가 남아 있으면 약 2초, 재부팅 직후에는 더 김). `/health`는 포트 대기 프로그램이 직접 답하므로 모델 상태를 뜻하지 않습니다. 이 프로그램이 띄우지 않은 워커(이전 대기 프로그램이 남긴 것)는 사용은 하지만 유휴 종료하지 않으니 `lmc stop`으로 내립니다.
- STT 서버는 이 Mac의 어떤 로컬 프로세스가 보낸 WAV 경로 요청이든 받아, 서버를 실행한 사용자 권한으로 읽습니다(127.0.0.1 전용, 인증 없음). 혼자 쓰는 Mac 기준으로 허용했습니다.
- `lmc`는 승인 후 메모리를 감시하지 않습니다. 예약을 넘는 작업은 감지하지 못하고, LTX 백엔드의 작업별 메모리(예: 2160p)도 `lmc`가 제한하지 않습니다. 모델이나 설정이 바뀌면 `lmc measure`로 다시 재야 합니다.
- 경로는 이 Mac 기준 절대 경로입니다.

## 라이선스

MIT. `patches/`의 패치는 Apache-2.0인 LTX Desktop을 수정합니다.
