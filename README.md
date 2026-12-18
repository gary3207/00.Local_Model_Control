# Local Model Control (lmc)

**English** · [한국어](README.ko.md)

A pre-launch memory guard for local AI models on a Mac Studio (M5 Ultra, 512 GiB unified memory) used by [Hermes Agent](https://hermes-agent.nousresearch.com). Right before Hermes loads a local model (LLM, image, video, speech-to-text, speaker diarization), `lmc` checks memory reservations and starts the model only when they fit. `lmc` itself runs no daemon: each launch path calls it, it decides, then it `exec`s the model. The only long-running helpers are the model servers themselves and `scripts/on_demand.py`, a small port holder that reserves nothing and starts its model through `lmc` on demand.

## How it works

```
lmc run <profile> -- <command...>
```

1. Takes `~/.hermes/local-ai/lmc.lock` (concurrent requests are decided one at a time) and drops finished entries from the ledger `lmc-ledger.json` (an entry lives while its PID and process start time match, within the same boot).
2. Held = reservations of ledger entries + reservations of running model processes that are not in the ledger (started outside `lmc`). A stopped model holds nothing; it is checked again when it starts. Only one `llm_slot` profile runs at a time.
3. Admits when `held + new ≤ cap_gib` **and** kernel-available memory `≥ held + new + min_free_gib`. Earlier reservations are charged in full, because an admitted model may not have allocated its memory yet. Admitted: writes the ledger entry and `exec`s the command (same PID). Refused: **exit 75**, with the shortfall (`short N GiB`) and the stop candidates (PID, profile, port, reservation, current footprint) on stderr. It never waits or queues.

| Command | Purpose |
|---|---|
| `lmc run PROFILE -- CMD...` | admit and exec, or exit 75 with the reason |
| `lmc status` | cap, held reservations, running model processes, available memory |
| `lmc stop PID... [--force]` | stop model processes the user chose (see below) |
| `lmc measure -- CMD...` / `lmc measure --pid PID [SECONDS]` | peak memory of a job, to set `reserve_gib` |

Decisions are logged to `~/.hermes/local-ai/lmc.log`. Run with `/usr/bin/python3 -I lmc.py ...` (Python 3.9 standard library only).

## When memory is short (the user picks what to stop)

Ports 8081 (Qwen4 on Splash) and 8090 (Cohere Transcribe 2 STT) are resident by default. 8082 (Qwen4 Heretic on llama.cpp, used by ADT) starts on the first request and stops after 20 minutes with no request in flight (`scripts/on_demand.py`); a refused start returns HTTP 503 with lmc's reason. When another model is refused, Hermes shows the shortfall and the candidates, stops only the ones the user selects (several allowed), then retries. Nothing is stopped without the user's choice.

- `lmc stop` only stops model processes (SIGTERM, waits up to 60 s) and refuses other PIDs.
- It refuses a busy process (exit 75): llama-server is checked via `/slots`, Splash via `/status`, the STT server via its `/status` busy flag. An unknown state also counts as busy, and one-shot jobs (mflux, one-shot `transcribe-cli`, ...) are always refused. `--force` sends SIGTERM regardless; use it only when the user approved interrupting the work.
- LTX (manual stop and the 20-minute idle stop) goes through the backend's `POST /api/system/shutdown-if-idle`. The backend checks running and queued generations, Assistant work and downloads (including IC-LoRA), closes admission for local and LAN requests, and only then exits. This endpoint is not in upstream LTX Desktop; apply [`patches/ltx-desktop-guarded-idle-shutdown.patch`](patches/ltx-desktop-guarded-idle-shutdown.patch) (applies to LTX Desktop `2ab055b`, Apache-2.0). Without it, `lmc stop` refuses LTX unless `--force` is given, and the idle stop never stops it.
- Stopped resident servers do not restart by themselves (`KeepAlive` off). Restart with `launchctl kickstart gui/$(id -u)/com.hermes.local-qwen4` (8081) or `.../com.hermes.local-stt` (8090); the restart is admitted by `lmc` too. While 8081 is down, jev-router's local delegation (`local-qwen4`) fails. While 8090 is down, STT falls back to a one-shot `lmc run stt -- transcribe-cli` per file.
- 8082 needs no restart: stopping its worker (`lmc stop`, shown on port 18082) only frees memory until the next request starts it again. `com.hermes.local-heretic` runs the port holder; `launchctl kickstart -k gui/$(id -u)/com.hermes.local-heretic` restarts it.

## Files

| Path | Role |
|---|---|
| `lmc.py` | admission, status, stop, measure |
| `profiles.json` | cap, `llm_slot`, per-profile reservation (GiB) and process-matching rule |
| `shims/` | entry points for the Hermes mflux image plugin (`image_gen.mflux.bin_dir`, `ming_python`) |
| `scripts/serve-qwen4.sh` | 8081 entry point (LaunchAgent `com.hermes.local-qwen4`); runs `serve-splash.sh`. `--llama-cpp` is the manual fallback to llama.cpp |
| `scripts/serve-splash.sh` | Splash 1.8.1 on 8081, DFlash2 draft, Korean PEFT LoRA, 1,000,000-token context, `lmc run splash-qwen4` |
| `scripts/serve-heretic.sh` | 8082 Qwen4 Heretic on llama.cpp with image/video input (LaunchAgent `com.hermes.local-heretic`): runs `on_demand.py` on 8082, which starts `serve-heretic.sh worker` (`lmc run heretic-qwen4`, internal port 18082) on demand |
| `scripts/on_demand.py` | Holds a port, starts the worker on the first request (one start for concurrent requests), stops it after `--idle` seconds with nothing in flight and `/slots` idle; `/health` does not wake it |
| `scripts/llm-switch.sh` | swap the llama.cpp model on 8081 with restore on failure (llama.cpp path only) |
| `scripts/ltx-backend.sh` | LTX backend start/status/stop (`media-run.sh` → `lmc run ltx`; stop via `lmc stop`) |
| `scripts/media-run.sh` | keeps the `media-busy` file that jev-router reads to avoid local delegation during LTX |
| `scripts/ltx-idle-stop.sh` | LaunchAgent `com.hermes.ltx-idle-stop`, every 120 s: after 20 idle minutes asks the backend for a guarded shutdown |
| `patches/` | LTX Desktop backend patch for the guarded shutdown |
| `scripts/stt_server.py` | 8090 resident STT: one transcribe.cpp model (Python binding, `build-shared` dylib), one request at a time, `GET /status` busy flag for `lmc stop` (LaunchAgent `com.hermes.local-stt`, `lmc run stt-server`). Needs the shared library: in transcribe.cpp, `cmake -B build-shared -DCMAKE_BUILD_TYPE=Release -DTRANSCRIBE_BUILD_SHARED=ON -DTRANSCRIBE_BUILD_TESTS=OFF -DTRANSCRIBE_BUILD_EXAMPLES=OFF && cmake --build build-shared -j` (leaves the CLI build in `build/` untouched) |
| `scripts/stt_client.py` | STT entry point for PLAUD and Hermes voice notes: uses 8090, else a one-shot `lmc run stt -- transcribe-cli`; prints transcribe-cli output |
| `tests/` | `/usr/bin/python3 -I -m unittest discover -s tests` (27 tests) |

Callers on this Mac: the scripts above, the mflux shims, the `minimax-video` plugin (`lmc run ltx`), the PLAUD plugin's local STT (`stt_client.py`, `nemotron-diar`), the Hermes voice-note STT command provider (`stt.provider: cohere`: ffmpeg to 16 kHz mono WAV, then `stt_client.py -l ko -o {output_path}`), and the STT/diarization skill instructions.

## Reservations

Reservation = max(drop in kernel-available memory, rise in wired memory, the runtime's own peak report) × 1.15–1.2, measured with the job running alone. Per-process RSS + footprint is not used: on MLX/Metal it overstates 2–3×.

| Profile | GiB | Basis |
|---|---|---|
| `splash-qwen4` (8081, llm_slot) | 80 | Splash `--max-memory 72G` plus margin. Full-load peak not measured |
| `qwen4` (llama.cpp fallback, llm_slot) | 80 | ctx 524,288: wired +33.8 GiB during a 162k-token prompt. At ctx 1,000,000 a 900k-token prompt peaked at 26.3 GiB footprint, measured on an already-loaded server, so not a full-cost figure |
| `heretic-qwen4` (8082) | 80 | provisional, not measured (same model size, ctx 262,144 + 0.9 GB mmproj) |
| `splash` | 80 | other Splash servers, provisional |
| `ltx` (also MiniMax video) | 160 | 540p / 1080p 5 s: footprint 18.6 / 20.5 GiB (macOS streams weights from disk). 2160p, 20 s, 50 fps not measured, hence the margin |
| `qwen-image` / `qwen-edit` | 64 / 68 | MLX peak 56.8 / 58.8 GB at 1024² |
| `z-image` / `fibo2-edit` / `ming` | 32 / 28 / 30 | MLX peak 25.8 / 17.9 GB; Ming wired +24.2 GiB |
| `stt` / `nemotron-diar` | 8 / 4 | wired +3.1 / +0.4 GiB on 30 min of audio |
| `stt-server` (8090) | 8 | resident; 29 min of audio: available memory -5.1 GiB, wired +1.3 GiB (window also held a one-shot CLI run) |
| `diarize` (pyannote, CPU) | 12 | 30 min of audio: process RSS peak 3.7 GiB |
| `llama-other` | 200 | any other llama-server; conservative, not measured |

`cap_gib` 384, `min_free_gib` 32. Measured 2026-12-12 to 12-18.

## Limits

- Only launches through the paths above are blocked before loading. A model started elsewhere (for example the LTX Desktop app from Finder) is counted at the next check, not prevented.
- STT through PLAUD and Hermes voice notes always goes through `stt_client.py` (the resident server or `lmc run stt`). STT or diarization the agent runs by hand is gated only because the skill tells it to use `stt_client.py` or `lmc run`; nothing forces it.
- 8082's first request after an idle stop waits for the model to load (about 2 s from a warm file cache; longer after a reboot). The port holder answers `/health` itself, so `/health` says nothing about the model. A worker it did not start (left over from an earlier port holder) is used but never idle-stopped; stop that one with `lmc stop`.
- The STT server accepts a WAV path from any local process and reads it with its own user's permissions (127.0.0.1 only, no authentication); acceptable on a single-user Mac.
- `lmc` does not watch memory after admission. A job that exceeds its reservation is not detected, and the LTX backend's memory per job (for example 2160p) is not limited by `lmc`. Re-measure with `lmc measure` when a model or its settings change.
- Paths are absolute paths on this Mac.

## License

MIT. The patch in `patches/` modifies LTX Desktop, which is Apache-2.0.
