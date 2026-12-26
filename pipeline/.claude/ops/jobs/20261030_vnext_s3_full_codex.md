# vNext S3 full codex half: 도구 + 실 codex smoke N20 + resume/kill 테스트 (2026-10-29/30)

상태: **smoke PASS, production follow run 미실행 (launch 대기).** Neon/R2 쓰기 0, git 0.
로컬 run(`data/s3_full_v1/full/`)은 읽기 전용(체크포인트된 part만, SHA 검증) — 쓰기/STOP/kill 0.
엔진 `tools/vnext_s3_codex_engine.py` **무수정** (SHA `79c40048d0075b17` = 로컬 run config SHA의 일부).

## 1. 도구 (`tools/vnext_s3_full_codex.py`, tests `tests/test_vnext_s3_full_codex.py` 20개, mock codex)

- 승인 계획(2026-10-29): label = routed 이미지만(T=0.9347, prompt 0.2.0 / contract v1.4, batch 8),
  cover = 모든 건물 v1.1(prompt 0.3.0, local top-12 후보, 엔진 shuffle), gpt-6.1-sol / effort low / ephemeral.
- prepared-file entry: 로컬 codex-ready 사본을 읽어 SHA·transform 검증 → per-call 임시 dir(`01.jpg`…) → `cx.run_codex`.
  사본 없음/SHA 불일치 → 호출 없이 `failed` 행. 무효 출력 → 1회 재시도 → `failed` 행.
- 출력 `--out`(append-only, 실행마다 새 part): `labels/ covers/ calls/ part-*.jsonl`, `ledger.json`, `progress.json`,
  `quota_probes.jsonl`, `runs.jsonl`. 하류 reader = `load_codex_latest(out, local_out)`.
- resume: label batch는 batch_n행 모두 있어야 유효, 건물 done marker. 로컬 retry pass → supersede + 재처리(동일 bytes는 reuse).
- quota: 시작 + 50 call마다 probe(4,570 tok/회). weekly ≥70% / window 소진 / usage-limit → in-flight 마무리 후 reset+5분까지 pause → 자동 재개.
- hard stop(exit 2): auth/model, retry율 >10%(최근 100), 토큰 N100 대비 +30%, usage 없는 call 6연속, token cap 460M, 엔진 SHA 불일치, 예외.
- 정지: `<out>/STOP`. 단일 인스턴스 OS lock.

## 2. 실 codex smoke N20 (out `data/s3_full_v1/codex_smoke/`, cap 400k)

대상: seed 순서 첫 20동(체크포인트 순서 == seed 순서 확인). 3회 실행: run1(13 call 후 **강제 kill**, taskkill /T) → run2(재개, 완주) → run3(0 call).

| 항목 | 결과 | N100 기준 |
|---|---:|---:|
| label | 8 call / 64장, **1,216.6 tok/장** (0.993×) | 1,225 |
| cover | 20 call, 평균 후보 10.75, **7,424.6 tok/call** (1.003×) | 4,494.5+270.66n = 7,404 |
| 재시도(attempt 2) / rc≠0 / usage 없음 | 0 / 0 / 0 | |
| label 유효 | 64/64 ok | |
| cover | 20/20 ok — tier1 14, tier2 2, tier3 3, none 1(review_required) | |
| bytes 검증 | 279 sent = 사본 파일 SHA/크기 = 행 SHA, 불일치 0 (label 64, cover 후보 215) | |
| 최대 변 | label 768 / cover 512 | |
| 건물 완결성 | 20/20 (routed 64 = label 행 64, cover 행 20, done marker 20) | |
| 중복 | 이미지 재전송 0, cover 재호출 0, 중복 유효행 0, torn batch 0 | |
| 토큰 합계(ledger) | **240,065** = label 77,863 + cover 148,492 + probe 3×4,570 | cap 400k |

- kill 시 in-flight 최대 2 call의 토큰은 ledger 미기록(ephemeral, 회수 불가) — 재실행에서 정상 재처리.
- 속도: 평균 label 12.2 s / cover 10.2 s per call, workers 2 → 약 11 call/min.
- quota probe: weekly(10080분) used 9.0% → 240k 토큰 후에도 9.0% (reset 2026-11-04 06:37 UTC).

## 3. 70% pause dry 시뮬레이션 (mock probe/clock, 실제 대기 0) — ALL PASS

실 probe 9% → 진행 / 69.9% → 진행 / **70.0% → reset+300s pause 후 재개** / 85% → pause / 5h window 100% → 해당 reset까지 /
`rate_limit_reached_type` → pause / probe 2회 불능 → hard stop / pause > 192h → hard stop.

## 4. 전체 추정

로컬 650동 기준 dry-run 외삽 ≈ 444M(건물당 routed 편차 큼; 531동 시점 395M). 승인 ~382M, cap 460M.
call 수 ≈ cover 39,248 + label ~11k → 약 75-80 h active(2 workers). 주간 70% 선에서 자동 pause.

## 5. Production launch (follow, out `data/s3_full_v1/codex`)

```
cd C:/Users/user/reference-crawling && PYTHONIOENCODING=utf-8 .venv/Scripts/python.exe tools/vnext_s3_full_codex.py --out data/s3_full_v1/codex --follow --workers 2 >> data/s3_full_v1/codex_full.log 2>&1
```
정지: `data/s3_full_v1/codex/STOP` 생성. 상태: `data/s3_full_v1/codex/progress.json`.
smoke dir은 별도라 production은 이 20동도 다시 호출(~226k tok, 무시 가능).

검증 스크립트(scratchpad): `smoke_check.py`, `pause_sim.py`, `check_order.py`.

## 검증 후 수정 + 본 실행 (2026-10-30, Claude)

- verify: 프롬프트/스키마 SHA = 검증된 N100·cover v1.1, 전송 바이트 279/279 일치, 재개 중복 0.
- 수정: (1) 최대 대기 192h를 누적이 아닌 연속 대기 기준으로(주간 2회째 pause에서 hard stop되던 문제),
  (3) reset 후에도 70% 이상이면 5→10→20…최대 60분 backoff(probe 남발 방지), (5) quota window key 분 단위 반올림 +
  첫 probe가 "unknown"에 기록되던 순서 수정. 테스트 2개 추가(23 passed).
- 예상 토큰 정정: 444M은 smoke 20개 외삽 오류. dry-run 773개 기준 **394M**(+probe ~4.6M) → 승인 382M 대비 +4%, cap 460M.
- 본 실행: `--out data/s3_full_v1/codex --follow --workers 2` (smoke 20개는 별도 dir이라 재호출, ~0.23M).

## 2026-11-02 update
- Measured quota: ~0.46M tokens per weekly 1% (11-02 01:22-06:19: 18.5M tokens = 30%→70%). ~46M/week, not the 146M lower bound assumed at launch.
- User decisions: weekly stop line 70% → **90%** (launch now adds `--weekly-stop-pct 90`); cover candidates stay **top-12**.
- Offline check on 2,270 codex covers: local-confident skip rejected (local top-1 in codex acceptable set 80.3% of 309); top-6/top-8 keep an acceptable image 97.45%/98.79% but save only 21%/14% (fixed ~4.5k tokens per call).
- Driver fix dce199c: transient OSError (WinError 5) retries the job 3x with backoff instead of a hard stop.
- ETA at 90%: ~9 weeks of codex-only usage (later if codex is used elsewhere).

## 2026-11-06 — codex run COMPLETE

- Finished 2026-11-05 22:10 UTC (state=done, final=true, no hard stop, 0 deferred).
- Labels: 39,248 buildings, 88,298 routed images, all status ok (1,231 tok/image).
- Covers v1.1 (top-12): 39,248 buildings, all status ok. default_tier: 1=27,290 / 2=2,556 / 3=6,283 / 4=2,246 / 5=68 / 6=79 / none=726.
- Tokens: ledger 404.5M (label 108.8M, cover 291.1M), under 460M cap; plan estimate was ~382M.
- Weekly quota: paused once at 90% (2026-11-04 09:20 UTC); early resets on 11-02, 11-04 and 11-05 let it finish ahead of schedule. Weekly usage at finish 75%.
- Transient WinError 5 on codex launch recurred throughout; the dce199c retry absorbed every case (no job hit 3 retries).
- Next: S4 cover selection (decisions D1/D5 pending with user; D2 = deterministic + codex compare for close margins after N100 cost estimate; D4 = accept codex + tier_downgrade review flag).
