# vNext S3 full local run: 도구 + N100 일관성 + 네트워크 smoke N10/N500 (2026-10-29)

상태: **smoke 완료, full run 미실행 (launch 대기).** codex/LLM/vision-API 호출 0, Neon/R2 쓰기 0, git commit 0.
LLM 비용 $0 (로컬 GPU + 이미지 fetch만). 동결 입력(`data/smoke_vnext/**`, `vnext_gallery_full_v1.db`,
`vnext_s6_lite_building_images_v1.jsonl`, probe v1) 수정 0.

## 1. 설계 (`tools/vnext_s3_full_local.py`, tests `tests/test_vnext_s3_full_local.py` 15개)

- 입력: `data/canonical/vnext_s6_lite_building_images_v1.jsonl` (699,038장 / 39,248동).
- fetch: `vnext_wp3_pool_sample` profile 그대로(UA/Accept, timeout 60s, RateLimiter 0.25s = **≤4 rps 전역**).
  5xx/429/network 3회 재시도(2s/8s, 429는 ≥30s), 404/410은 실패 기록만.
- 정규화(holdout fetch 도구와 동일, 메모리 내): RGB JPEG ≤1024는 원본 바이트, 그 외 RGB+LANCZOS 1024+q92. **원본은 디스크에 안 씀.**
- 이미지별: raw SHA, pixel SHA, pHash64, SigLIP-2 임베딩(fp16, batch 32 stream 순서),
  probe v1 `hybrid_emb_zs2`(cam_t 0.6) 라벨, routing(< 0.9347), COVERS v1.1 local rank top-12.
- 보관물: codex-ready 사본만 — label 768(routed만), cover 512(top-12 후보만), 엔진 `prep_images`와 byte 동일.
- resume: 건물 단위 part flush(2048장 또는 600s) → 파일 fsync 후에만 checkpoint 줄 추가. crash 시 torn tail /
  미체크포인트 part 폐기 후 해당 건물 재처리. config SHA/파일 SHA 불일치면 재시작 거부.
- 정지: out dir에 `STOP` 파일, Ctrl+C(2회=강제), free < 50 GB → 진행 중 건물만 마치고 flush 후 종료.

## 2. N100 일관성 (offline, 1,656장) — PASS

라벨 불일치 0/1,656, max |dP| 1e-6, routed 178 동일, pixel SHA 차이 0, emb min cos 0.9999998, cover top-12 100/100,
label 사본 178 / cover 사본 1,141 byte 동일. 리포트 `data/s3_full_v1/consistency_n100/consistency_report.json`.

## 3. 네트워크 smoke (`--seed-order`, out `data/s3_full_v1_smoke/{n10,n500}`, gitignored)

| 항목 | N10 | N500 |
|---|---:|---:|
| 건물 / 이미지 | 10 / 170 | 500 / 8,698 (17.4장/동) |
| ok / 실패 | 170 / 0 | 8,688 / 10 (0.115%) |
| 실패 사유 | — | DecompressionBombError 9 (divisare, >178.9M px, 3동), http_404 1 |
| 재시도 후 회복 | 0 | 8 (IncompleteRead) — 전부 ok |
| routed | 45 (26.5%) | 1,111 (**12.8%**) |
| codex 사본 | label 45 / cover 107 | label 1,111 / cover 5,322 (10.6/동) |
| 보관 bytes / ok 이미지 | 47.8 KB (소표본) | **35.0 KB** (codex 29.2 + preds 3.5 + emb 2.3) |
| 보관 bytes / 건물 | 813 KB | **609 KB** |
| 디스크 피크 (out dir) | 8.2 MB | 305 MB (= 최종치, tmp 잔여 0) |
| 다운로드량 (저장 안 함) | 98 MB | 5.80 GB (668 KB/장) |

처리 속도 (fetch-bound):

| 구간 | fetch workers | img/s (= fetch rps) |
|---|---:|---:|
| N10 | 6 | 2.75 (fetch 구간 2.9) |
| N500 1구간 (kill 전 3,839장) | 6 | **2.92** — worker-bound (큰 원본 다운로드 지연) |
| N500 2구간 (resume 5,181장) | 10 | **3.88** — 4 rps 상한 도달 (1초 버킷 피크 5 = 타임스탬프 jitter, 평균 ≤4) |

GPU(RTX 5070 Ti, idle 기준 ~7%): N500 2구간 평균 11.5%, p95 33%, >15% 샘플 5.8% → GPU는 사실상 놀고 있음.

**Resume 테스트** (N500 3,839장 시점 `Stop-Process -Force` 하드 kill, part 3 flush 전):
- 재시작: `done 201; to do 299` (체크포인트 2 part = 201동). 미체크포인트 23동(306 사본)은 재처리.
- 체크포인트된 2,653 파일(parts/emb/codex 사본) 전부 byte 동일, checkpoint 앞 2줄 byte 동일.
- 재처리 23동의 orphan 사본 306개: 누락 0, 내용 차이 0. 최종 중복 건물 0, 중복 이미지 행 0, codex 파일 6,433 = 참조 6,433 (비참조 0).
- 교차 실행(N10 vs N500 동일 10동): 라벨/routed/사본/cover 후보·default 차이 0. 마지막 1동만 max |dP| 8.2e-4
  (N10에서 마지막 partial batch → fp16 batch 구성 차이). resume 후 재처리 건물도 같은 수준 drift 가능(라벨 영향은 경계값만).

## 4. Full run 예측 (39,248동 / 699,038장)

| 항목 | 값 |
|---|---|
| 시간 (`--fetch-workers 10`, 3.88 img/s) | **≈ 50 h** (기본 6 workers면 ≈ 66 h) |
| 보관 디스크 | **≈ 24.5 GB** (codex 20.4 + preds 2.4 + emb 1.6), jpg 약 50만 개 (shard 1000동 단위) |
| C: 여유 | 317 GB → 종료 시 ~292 GB, 50 GB 가드 여유 충분 |
| 네트워크 다운로드 | ≈ 467 GB (디스크에 안 남음) |
| 예상 실패 | ≈ 0.1% (~800장; 대부분 DecompressionBomb) |
| 예상 routed | ≈ 11–13% (~85k장 → codex label 대상) |

WebP 질문: 유지 판단 = JPEG. 속도는 4 rps 상한(10 workers로 이미 도달)이라 포맷 축소로 빨라지지 않고, 보관물은 이미
codex 사본(JPEG q80, N100 검증 바이트)만 남겨 ~25 GB. WebP 재인코딩/CDN WebP 요청은 검증된 픽셀·임베딩과 달라짐.

## 5. Launch / resume / stop

```bash
# launch (Git Bash) — 같은 명령 재실행 = resume
cd /c/Users/user/reference-crawling && PYTHONIOENCODING=utf-8 nohup /c/Users/user/venvs/vnext-vision/Scripts/python.exe \
  tools/vnext_s3_full_local.py --seed-order --fetch-workers 10 --out-dir data/s3_full_v1/full \
  >> data/s3_full_v1/full_run.log 2>&1 &
```

- 진행: `data/s3_full_v1/full/progress.json` (done/left, img/s, ETA, bytes, free GB), 로그 60s마다.
- 정상 정지: `touch data/s3_full_v1/full/STOP` → 진행 중 건물 flush 후 종료. 재개 전 `STOP` 파일 삭제 후 같은 명령.
- 강제 종료/정전도 안전(위 resume 테스트). `--fetch-workers`는 config SHA에 안 들어가므로 바꿔서 재개 가능.
- 선택: smoke N500 결과(500동 = seed-order 앞 500동, 동일 config SHA `c3c7b6e3…`)를 `data/s3_full_v1/full`로 복사하면
  그 500동은 건너뜀(~0.6 h 절약). 안 하면 smoke 폴더(`data/s3_full_v1_smoke/`, 299 MB)는 삭제 가능.

## 6. 미결 (사용자 결정)

- DecompressionBombError(≈0.1%): holdout 정규화와 동일하게 실패로 기록 중. PIL 픽셀 한도 상향 시 정규화 계약이 바뀜 →
  full run 후 해당 행만 별도 retry pass로 처리할지 결정 필요.

## 하드닝 (2026-10-29, full run 진행 중 코드 수정 — 라이브 프로세스는 구 코드 `d2f789bf…` 그대로 실행 중)

verify MAJOR 1건과 MINOR 1·2·8을 반영했다. 도구 sha `e20bfc66…`. config SHA는 `c3c7b6e3…`로 바뀌지 않았다(도구 자신의 SHA는 config에 들어가지 않음).
따라서 라이브 run을 새 코드로 resume할 수 있다. 정상 fetch의 행·part·사본 포맷은 그대로이고, 추가된 것은 필드뿐이다.

| 항목 | 내용 |
|---|---|
| circuit breaker | 전 worker 합산 연속 20회 retryable 실패(network/5xx/429)가 나면 fetch를 전면 정지한다. known-good URL(마지막 ok URL)을 5 s부터 300 s까지 backoff로 probe하며 최대 12 h 기다린다(`--breaker-threshold/--breaker-max-hours/--probe-url`). outage와 관련된 최종 실패는 복구 후 재-fetch한다(행에 `fetch.breaker_requeues`가 붙음, 이미지당 최대 5회). 12 h가 지나도 복구되지 않으면 그 건물은 checkpoint하지 않고 clean stop한다(`stop_reason network_outage`, exit 3). 다음 실행에서 해당 건물을 재처리한다. |
| `--retry-failed` | 최신 레코드에 `retryable=true` 실패 행이 있는 건물을 통째로 재-fetch·재계산해 새 part에 쓴다. checkpoint 줄에 `retry_pass/supersedes/superseded_stats`가 붙고, 사본 파일명에 `.<retry_pass>` 접미사가 붙는다(기존 사본은 덮어쓰지 않음). 404/410/4xx/decode(DecompressionBomb)는 재시도하지 않는다. 범위는 `--retry-codes`로 제한할 수 있다. |
| 리더 | 하위 도구는 반드시 **`load_latest(out)`**를 써야 한다(건물별 최신 레코드만, `read_outputs` = alias). `retry_selection`, `building_stats`도 제공한다. |
| torn checkpoint | 첫 줄이나 유일한 줄이 torn이거나 마지막 줄에 개행이 없으면 resume 때 유효 줄만 남기고 다시 쓴다(text mode라 CRLF가 일관됨). |
| 기타 | `--fsync-copies`를 추가했다. runs.jsonl·manifest에 `invocation`(fetch_workers, tool_sha256, argv, breaker, pid)을 기록한다. `heartbeat.json`(60 s)과 live-run 검사를 추가해, 같은 out dir에 두 번째 프로세스가 뜨면 거부한다. 하드 kill 직후에는 15분을 기다리거나 `--skip-live-check`를 쓴다. 대기 중에도 600 s 시간 기준 flush가 일어난다. |

검증(offline, scratch `…/scratchpad/hardening/`):
- N100 consistency에서 구 코드와 새 코드 결과가 **byte 동일**하다. parts 2, emb 2, codex 사본 1,319개(label 178 / cover 1,141) 모두 같다. checkpoint 줄은 ts만 다르다. 기존 `data/s3_full_v1/consistency_n100`과도 동일하며 둘 다 `pass`다.
- 교차 resume: 구 코드로 만든 partial(`--part-max-images 200`, checkpoint 3줄 + torn 4번째 줄)을 **새 코드**로 resume한 결과와 **구 코드**로 resume한 결과를 비교했다. 파일 1,351개 byte 동일, checkpoint 동일.
  - 참고: resume 경계 이후 part(6–8)는 무중단 run과 batch 경계가 달라 byte가 다르다. 이것은 기존 MINOR 4(fp16 batch drift)이며 이번 수정과는 무관하다. 사본 차이는 0이다.
- 테스트: 기존 15개에 9개를 추가했다(breaker 단위, outage mock 시 재-queue 결과가 정상 run과 동일, 포기 시 outage 실패 미-checkpoint, torn 첫 줄 및 개행 누락, building_stats, retry supersession + latest loader, 잘못된 retry 줄 거부, live check). `pytest tests/ -q`: **1386 passed, 23 skipped**.

명령 (Git Bash):

```bash
# 1) 라이브 run을 새 코드로 갈아타기(선택, breaker 보호를 받으려면): 정상 정지 → runs.jsonl에 "end" 확인 → STOP 삭제 → resume
touch data/s3_full_v1/full/STOP        # in-flight 건물 flush 후 종료
rm data/s3_full_v1/full/STOP
cd /c/Users/user/reference-crawling && PYTHONIOENCODING=utf-8 nohup /c/Users/user/venvs/vnext-vision/Scripts/python.exe \
  tools/vnext_s3_full_local.py --seed-order --fetch-workers 10 --fsync-copies --out-dir data/s3_full_v1/full \
  >> data/s3_full_v1/full_run.log 2>&1 &
# 2) full 완료 후 retry pass (먼저 --dry-run으로 대상 수 확인, model/fetch 없음)
PYTHONIOENCODING=utf-8 /c/Users/user/venvs/vnext-vision/Scripts/python.exe tools/vnext_s3_full_local.py \
  --retry-failed --dry-run --out-dir data/s3_full_v1/full
PYTHONIOENCODING=utf-8 nohup /c/Users/user/venvs/vnext-vision/Scripts/python.exe tools/vnext_s3_full_local.py \
  --retry-failed --fetch-workers 10 --fsync-copies --out-dir data/s3_full_v1/full >> data/s3_full_v1/full_run.log 2>&1 &
```

주의: retry pass와 resume은 같은 out dir에서 동시에 돌리면 안 된다(live check가 거부함). retry pass가 중단되면 같은 명령을 다시 실행하면 된다.
구 코드(`d2f789bf…`)로 retry part가 있는 dir을 resume하면 "checkpointed twice"로 거부된다(fail-closed).

## 7. 산출물

- 도구/테스트: `tools/vnext_s3_full_local.py` (smoke·launch 시 sha `d2f789bf…`, 하드닝 후 `e20bfc66…`), `tests/test_vnext_s3_full_local.py` (하드닝 후 24개; pytest 1386 pass / 0 fail)
- `data/s3_full_v1/consistency_n100/`, `data/s3_full_v1_smoke/n10/`, `data/s3_full_v1_smoke/n500/` (`runs.jsonl`에 kill+resume 2회 기록)
- smoke 측정 스크립트(일회성): scratchpad `s3smoke/{run_smoke.sh,monitor.py,analyze.py,verify_resume.py,detail.py}`

## 2026-11-05 — local run COMPLETE

- All 39,248 buildings / 699,038 images processed (finished 2026-11-04 20:16 UTC after many memory-reaper restarts; resume via checkpoint each time).
- ok 698,790 / failed 248 (decode_error 195, http_404 53 — both non-retryable; `--retry-failed --dry-run` selects 0).
- routed (codex label) 88,298 images; cover copies 417,858.
- Kept on disk: codex label copies 5.83 GB, cover copies 14.24 GB, emb 1.61 GB, preds 2.46 GB.
- Divisare cache-MISS slowdown on 2026-11-03 (80-106 s/img) worked around by running the 4,700 architizer-only buildings first (`--buildings-file`); MISS recovered to ~2 s by 2026-11-04.
