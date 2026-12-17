# Local Model Control (lmc)

Mac Studio(M5 Ultra, 통합 메모리 512 GiB)에서 Hermes가 로컬 모델(LLM·이미지·영상·STT·화자분리)을 올리기 **직전에** 메모리 예약을 확인하고, 조건을 만족할 때만 실행하는 안전장치입니다. 상주 프로세스는 없습니다.

## 동작

```
lmc run <프로필> -- <명령...>
```

1. `~/.hermes/local-ai/lmc.lock`을 잡고(동시 요청은 한 건씩) 원장 `lmc-ledger.json`에서 종료된 항목을 지웁니다.
2. 점유 = 원장 항목 예약 + 원장에 없지만 실행 중인 모델 프로세스의 예약. 꺼진 모델은 예약을 잡지 않습니다(8081 포함, 다시 켤 때 승인받음). `llm_slot` 프로필은 한 번에 하나만 뜹니다.
3. `점유 + 새 예약 ≤ cap_gib`이고 커널 가용 메모리 `≥ 점유 + 새 예약 + min_free_gib`이면 원장에 기록하고 명령을 `exec`합니다(PID 유지). 먼저 승인된 프로세스가 아직 할당하지 않은 메모리를 다음 요청이 재사용하지 못하도록 기존 예약을 전액 반영합니다. 이미 메모리를 쓴 모델도 전액 반영하므로 메모리가 빡빡하면 보수적으로 거부할 수 있습니다. 거부는 **exit 75**이며 stderr에 부족량(`short N GiB`)과 내릴 후보(PID·프로필·포트·예약·현재 사용량)를 씁니다. 대기하지 않습니다.

`lmc status`는 현재 예약과 가용 메모리를, `lmc measure`는 예약값을 정하기 위한 피크 메모리를 보여 줍니다. 결정 기록은 `~/.hermes/local-ai/lmc.log`에 남습니다.

## 메모리가 부족할 때 (사용자가 내릴 모델 선택)

8081(Qwen4)·8082(Qwen4 Heretic)는 기본으로 떠 있습니다. 다른 모델이 거부되면 Hermes는 부족량과 후보를 보여 주고 사용자가 고른 것만(복수 선택 가능) 내린 뒤 다시 시도합니다. 사용자의 선택 없이 내리지 않습니다.

```
lmc stop PID... [--force]
```

- 모델 프로세스만 종료합니다(SIGTERM, 최대 60초 대기). 모델이 아닌 PID는 거부합니다.
- 사용 중이면 거부(exit 75): llama-server는 `/slots`, Splash는 `/status`를 확인합니다. LTX 수동·자동 종료는 백엔드의 `/api/system/shutdown-if-idle`로 통일합니다. 백엔드가 진행·대기 중 생성, Assistant 작업, 다운로드(IC-LoRA 포함)를 확인하고 로컬·LAN의 새 작업 접수를 닫은 뒤 종료합니다. 구버전 백엔드, 상태 미확인, 일회성 작업(mflux·STT 등)은 종료하지 않습니다. `--force`는 사용자가 중단을 승인했을 때만 씁니다.
- 내린 상주 서버는 자동으로 다시 뜨지 않습니다(KeepAlive 꺼짐). 다시 켜기: `launchctl kickstart gui/$(id -u)/com.hermes.local-qwen4` (8081), `.../com.hermes.local-heretic` (8082). 다시 켤 때도 lmc 승인을 거칩니다. 8081이 꺼져 있으면 jev-router의 로컬 위임(`local-qwen4`)은 실패합니다.

## 구성

| 파일 | 역할 |
|---|---|
| `lmc.py` | 승인 검사, 상태, 측정, 선택한 모델 종료 (Python 3.9 표준 라이브러리, `/usr/bin/python3 -I`) |
| `profiles.json` | 상한, LLM 자리, 프로필별 예약(GiB)과 프로세스 식별 규칙 |
| `shims/` | Hermes mflux 플러그인용 실행 진입점 (`image_gen.mflux.bin_dir`, `ming_python`) |
| `scripts/serve-qwen4.sh` | 8081 Qwen4 상주 서버 (LaunchAgent `com.hermes.local-qwen4`), 기본 `serve-splash.sh`; `--llama-cpp`는 기존 엔진으로 수동 복구할 때 사용 |
| `scripts/serve-splash.sh` | Splash 1.8.1, 로컬 DFlash2·한국어 PEFT LoRA, 1,000,000토큰, `lmc run splash-qwen4` (80 GiB) |
| `scripts/serve-heretic.sh` | 8082 Qwen4 Heretic 상주 서버, 이미지·비디오 입력 (LaunchAgent `com.hermes.local-heretic`), `lmc run heretic-qwen4`로 기동 |
| `scripts/llm-switch.sh` | 8081 모델 교체, 실패 시 복원 |
| `scripts/ltx-backend.sh` | LTX 백엔드 start/status/stop (`media-run.sh` → `lmc run ltx`) |
| `scripts/media-run.sh` | jev-router가 보는 `media-busy` 표시 파일 관리 |
| `scripts/ltx-idle-stop.sh` | 20분 유휴 시 LTX 종료 (LaunchAgent `com.hermes.ltx-idle-stop`, 120초마다). 생성·다운로드 중이거나 상태를 모르면 종료하지 않음 |
| `tests/test_lmc.py` | `/usr/bin/python3 -I -m unittest discover -s tests` |

## 예약값 (2026-12-12 실측 기준)

예약 = max(커널 가용 메모리 감소, wired 증가, 런타임 자체 피크) × 1.15~1.2. 프로세스 RSS+footprint는 MLX/Metal에서 2~3배 부풀어 쓰지 않습니다.

| 프로필 | 예약 GiB | 측정 |
|---|---|---|
| qwen4 (LLM 자리) | 80 | ctx 524288, 162k 토큰 입력 처리 중 wired +33.8 GiB |
| heretic-qwen4 | 80 | 미측정 잠정값 (같은 구조, ctx 262144 + mmproj 0.9 GB) |
| ltx | 160 | 540p·1080p 5초: footprint 18.6·20.5 GiB (macOS는 디스크 스트리밍). 2160p·20초·50fps 미측정이라 여유를 둠 |
| qwen-image / qwen-edit | 64 / 68 | MLX 피크 56.8 / 58.8 GB (1024²) |
| z-image / fibo2-edit / ming | 32 / 28 / 30 | MLX 피크 25.8 / 17.9 GB, wired +24.2 GiB |
| stt / nemotron-diar | 8 / 4 | wired +3.1 / +0.4 GiB (30분 음성) |
| diarize (pyannote CPU) | 12 | 30분 음성 기준 |
| llama-other | 200 | 프로필 없는 llama-server (미측정, 보수값) |

상한 `cap_gib` 384, `min_free_gib` 32.

## 한계

- Hermes 경로(위 스크립트·shim·스킬)로 띄운 모델만 사전 차단합니다. 그 밖에서 띄운 모델은 다음 검사 때 집계만 됩니다.
- 실행 중 예약 초과는 감지하지 않습니다. 모델·설정이 바뀌면 `lmc measure`로 다시 재고 `profiles.json`을 고칩니다.
- 경로는 이 Mac 기준 절대 경로입니다.

## 라이선스

MIT
