# vNext WP3 COVERS v1.1 smoke: fallback ladder + local top-12 후보 (2026-10-29)

상태: **완료 — 게이트 FAIL (사전등록 채점).** `COVER v1.1 smoke: armB top12 FAIL (top1 98.0%, top3 98.0%, crit 2),
armA exNULL 33/34 covered, tokens 952984`. 실패 2동은 top-12 절단 때문이 아님(arm A 전체 갤러리도 같은 2동·같은
pick으로 실패) → gold 라벨과 judge의 tier 판단 불일치. codex 952,984 / 1,100,000 token. Neon/R2 0, git commit 0,
동결 입력(`wp3_n100_v1/`, `wp3_pool_v1/`, 사전등록·후보·codex 산출물·judge queue/chunk) 수정 0.

## 1. 범위

- COVERS 계약 v1.1 (`docs/vnext/CONTRACT_COVERS.md` sha `bbda128e…`): 기본 fallback ladder tier 1..6,
  NULL은 해당 tier가 하나도 없을 때만.
- arm A: ex-NULL 34동, 전체 갤러리 → codex cover prompt v0.3 (참조 arm).
- arm B: 100동 전체, local v1.1 tier rank top-12 → codex v0.3. top-12 = 전체 갤러리인 ex-NULL 15동은 arm A 기록 재사용.
- 채택 게이트(top-12를 full run에 사용): arm B top-1 ≥95%, top-3 ≥99%, critical 0.
- 사전등록 `data/smoke_vnext/wp3_cover_v11_v1/preregistration.json` sha
  `defd9b556fa19a7bd33c15003fa8df397e40030b7d27aebab9a2e5bf3adcda16` (ledger 생성 전 작성).

## 2. 실행 경과

- 1차 codex 에이전트가 arm A **17/34**에서 조기 종료(13:50, ledger run 요약 없음 → 에이전트 종료로 background 프로세스도 끝남).
- 메인 루프가 `C:/Users/user/AppData/Local/Temp/claude/C--Users-user-reference-crawling/c1cc4388-e0ee-442c-8371-05d6e3a8c7fc/scratchpad/run_cover_v11.sh`
  로 재개: 사전등록 SHA 검사(`sha256sum -c`) → arm A resume(남은 17동, 146,676 tok) → arm B
  (`--reuse-from codex_arm_a/cover.jsonl`, 신규 85 call, 648,996 tok). stop_reason 없음, retry 0.
- `tools/vnext_wp3_cover_v11_judge_queue.py` → 7동 queue(ex-NULL 6 + covered 1, pick 22장, 갤러리 105장, chunk 1개).
- judge(Claude, 블라인드, chunk + 이미지만 열람) → `judge_decisions.jsonl` 7/7 (22 pick 중 accept 21, reject 1).
- `tools/vnext_wp3_cover_v11_eval.py` 실행 → `eval.md` / `eval.json` (complete=True). **eval 도구 수정 없음**
  (sha `967edad0…` 그대로, 정상 실행).

## 3. 산출물 (`data/smoke_vnext/wp3_cover_v11_v1/`)

- `codex_arm_a/{cover,calls}.jsonl` (34 ok), `codex_arm_b/{cover,calls}.jsonl` (100 ok: 신규 85 + 재사용 15),
  `ledger.json`, `quota_probes.jsonl` (arm A 전 8.0%), `stdout_arm_{a,b}.txt`
- `judge_queue.json` (unblinded key), `judge_chunks/chunk_1.json`, `judge_decisions.jsonl`
- `eval.md` sha `bb2a9f16…`, `eval.json` sha `aa642843…` (최종). `eval_interim_b1dc5737.{md,json}` (중간, 보존)

## 4. 결과 (사전등록 채점, judge 반영)

| 항목 | n | top-1 | top-3 | critical | NULL |
|---|---:|---:|---:|---:|---:|
| **arm B 전체** | 100 | **98/100 (98.0%)** | **98/100 (98.0%)** | **2** | 1 |
| arm B 기존 covered | 66 | 66/66 | 66/66 | 0 | 0 |
| arm B ex-NULL | 34 | 32/34 (94.1%) | 32/34 | 2 | 1 |
| arm B divisare | 50 | 50/50 | 50/50 | 0 | 0 |
| arm B architizer | 50 | 48/50 (96.0%) | 48/50 | 2 | 1 |
| arm A ex-NULL (전체 갤러리) | 34 | 32/34 (94.1%) | 32/34 | 2 | 1 |
| 참조: local v1.1 rank 단독 (token 0, gold만) | 100 | 84/100 | 95/100 | 5 | 1 |
| 참조: local v1.1 rank 단독 — covered / ex-NULL | 66 / 34 | 52 / 32 | 62 / 33 | 3 / 2 | 0 / 1 |

- 게이트: top-1 98% ≥95% 통과, **top-3 98% <99% 미달, critical 2 >0 미달 → FAIL**.
- arm A covered(비-NULL) **33/34** (나머지 1동 bld_038599는 gold best tier 없음 → NULL이 정답).
- arm A vs arm B 같은 pick 32/34; 다른 2동(bld_019481, bld_035446)은 judge가 양쪽 pick 모두 accept (tier 3).
- 중간 평가의 잠정 critical bld_031142·bld_032090은 judge tier 보정(각 3, 4)으로 정답 처리.
- 최종 tier 분포 (arm B pick, judge 보정): 1:63, 2:11, 3:17, 4:8, 없음:1 (covered 1:61/2:5, ex-NULL 1:2/2:6/3:17/4:8/없음:1).
  arm A codex default_tier: 1:1, 2:7, 3:17, 4:8, none:1.

### miss / critical 전체 목록

| bld | src | 사전등록 판정 | gold best | codex pick (A=B) | judge 판단 / 이유 |
|---|---|---|---:|---|---|
| bld_033525 | architizer | top-1·top-3 miss, **critical** | 1 (g12, g03, g01) | g05 tier 2, 2순위 g12 | best 2. 호텔 바+옥상 테라스, 건물 전체 외관 없음. g05 목재 퍼걸러 테라스(외부, 건물 일부 = tier 2), g12 퍼걸러+유리 바 파사드(tier 2로 하향), g01/g03은 테라스 가구·바다 전망(건축 거의 없음). 두 pick 모두 accept |
| bld_034296 | architizer | top-1·top-3 miss, **critical** | 1 (g09만) | g03 tier 2, g09·g04 | best 2. Hydra 석조 주택 리노베이션, 전체 외관 사진 없음. g03 붉은 문 석조 파사드, g09 테라스 테이블 있는 석조 파사드(gold tier 1 → judge tier 2), g04 퍼걸러 아래 돌계단. 세 pick 모두 accept. g13은 마을 고사진(프로젝트 아님) |
| (참고) bld_034258 | architizer | 정답 (top-1 g09 judge accept) | 1 | 3순위 g07 | g07 reject·critical: 가로 풍경, 파빌리온이 담 뒤로 작게 보이고 키오스크 잘림 → tier 2인데 tier-1 외관(g05, g09) 있음(경계 사례). top-1만 critical 집계 → 점수 영향 없음. g07은 gold acceptable 집합에 있었음 |

- 원인: 두 동 모두 gold가 tier 1로 본 이미지를 judge가 tier 2로 봄. 사전등록상 judge 보정 tier는 pick 이미지에만
  적용되고 gold_best_tier는 바꾸지 않음 → 034296은 유일한 gold tier-1 이미지(g09)가 judge에 의해 tier 2가 되어
  어떤 pick도 정답이 될 수 없는 상태(사전등록 규칙의 내적 모순). 두 동 모두 gold tier-1 이미지가 top-12 후보 안에
  있었고 arm A 전체 갤러리도 동일 결과 → **top-12 절단 손실 0건**.
- 민감도(사전등록 아님, 판정 변경 아님, scratchpad `sensitivity.py`):
  S1 gold_best를 judge 보정 tier로 재계산 → arm B 99/100, top-3 99%, crit 1 (033525만) → FAIL;
  S2 judge best_tier_present로 대체 → arm B 100/100, top-3 100%, crit 0 → PASS. arm A도 동일.

## 5. Token

| arm | calls | tokens | 평균/call | 평균 이미지 | 추정 4700+258.5n | 실측/추정 |
|---|---:|---:|---:|---:|---:|---:|
| A (전체 갤러리) | 34 | 299,418 | 8,806 | 15.85 | 8,798 | 1.001 |
| B (top-12, 신규) | 85 | 648,996 | 7,635 | 11.64 | 7,708 | 0.991 |

- ledger 952,984 (quota probe 4,570 포함, 120 call, 1,528장) / cap 1.1M; 사전등록 추정 928,822 (+2.6%).
- v0.3 실측 fit (119 call): **4494.5 + 270.66·n** (R² 0.969) → 투영에 사용.

### Full-run 투영 (39,248동 / 699,038장; label 92.06M = WP3 N100 T_primary; 주간 용량 LB 146.4M, 70% 102.5M)

| 시나리오 | cover | total | 주 (70% LB) | 주 (100% LB) |
|---|---:|---:|---:|---:|
| **top-12 전 건물** | 289.5M | **381.6M** | **3.72** | 2.61 |
| 전체 갤러리 전 건물 | 365.6M | 457.7M | 4.47 | 3.13 |
| top-12 + v0.2 local-confident skip | 251.9M | 343.9M | 3.36 | 2.35 |

- 평균 갤러리 17.81 → min(n,12) 10.65: top-12가 cover token −76.1M (−20.8%), 0.74주 절약.
- v1.1은 모든 건물이 cover call (NULL-by-design 없음). WP3 N100 T_primary 투영(400.1M, 3.9주)보다 낮음.
- **v0.2 local-confident skip: 폐기 권장.** v1.1 규칙으로 top-1 10/13 (76.9%, crit 0) — 95% 기준에 크게 미달,
  절약 37.6M (0.37주)뿐.

## 6. 판단 / 다음 단계 (사용자 결정)

- 사전등록 판정은 **FAIL** 그대로. 다만 실패는 top-12 vs 전체 갤러리 차이가 아니라 gold/judge tier 경계
  (tier 1 "전체 외관" vs tier 2 "건물 일부") 불일치 2동이며, arm A(전체 갤러리)도 같은 점수.
- 선택지: (a) 사전등록대로 전체 갤러리로 full run (4.47주) — 그러나 전체 갤러리도 같은 2동 실패라 정확도 이득 없음;
  (b) gold/judge 불일치 2동을 별도 adjudication 후 새 사전등록으로 재판정(추가 codex 0); (c) tier 1/2 경계 정의를
  계약에 명확화. top-12 채택 여부는 사용자 결정.
- 사전등록 규칙 개선점: judge가 gold tier-1 이미지를 전부 하향하면 gold_best_tier도 재계산해야 내적 모순이 없음.

## 7. 검증

- `pytest tests/ -q`: 1362 passed, 23 skipped (2026-10-29)

## 독립 검증 + 사후 해석 (2026-10-29, Claude)

- verify: eval.md 헤드라인 전부 재계산 일치. 사전등록 판정 **FAIL**(top-1 98%, top-3 98%, crit 2) 그대로 유지.
- 실패 2건(bld_033525, bld_034296)은 arm A와 arm B가 같은 사진을 골랐다 → top-12 절단으로 잃은 것은 0.
- 두 건 모두 사진별 gold 라벨이 "외관 전체(1단계)"로 잘못 붙은 경우였다. 034296은 judge가 1236을 2단계로 정정.
  033525의 gold 1단계 사진 1551/1552는 judge 대상이 아니었으므로 Claude가 사후 확인: 둘 다 옥상 테라스
  가구 장면(건물 외관이 보이지 않음) → 1단계 아님. 정정 시 arm B 100/100, crit 0 (verify S2 민감도와 일치).
- 사후 해석이므로 게이트 판정은 바꾸지 않는다. 결론: top-12는 전체 갤러리와 동등, 실패 원인은 gold 라벨.
- 경미: 재개·arm B 전 quota probe 미실시(D2), 첫 부분 실행 ledger runs 요약 누락(D3, 합계는 일치),
  judge chunk 경로에 idx 노출(D4, 정보).
