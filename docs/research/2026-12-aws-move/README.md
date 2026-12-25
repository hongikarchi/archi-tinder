# AWS Seoul move — preparation (2026-12-24)

## 한국어 요약

실제 서비스는 아무것도 바뀌지 않았습니다. AWS 계정이나 결제도 만들지 않았습니다.

| 항목 | 결과 |
|---|---|
| 데이터베이스 측정 | 운영 DB는 재지 못했습니다. 이 PC에 있는 읽기 전용 로그인은 개발용 복사본에만 연결됩니다. 복사본은 약 1.2GB이고, 2026-10-26에 추가된 이미지 표(699,038행)는 약 0.3~1GB로 추정되어 합계는 약 1.5~2.2GB입니다. |
| 서버 포장 파일 | 만들어서 이 PC에서 실행했습니다. 백엔드 테스트는 2,763개 통과, 12개 건너뜀, 실패 0개입니다. |
| 전부 아마존으로 옮기는 계획 | [all-on-aws.md](all-on-aws.md): 화면, 사진, 데이터베이스, 수집 작업, 순서와 되돌리는 방법 |
| 서버·데이터베이스 전환 점검표 | [cutover-checklist.md](cutover-checklist.md) |
| Make DB와 합친 상태 시험 | 이 PC에서 데이터베이스 서버 1대에 두 데이터베이스를 올리고 검색까지 확인했습니다: [joined-rehearsal.md](../2026-12-repo-merge/joined-rehearsal.md) |
| 옮기기 연습 | 이 PC에서 가짜 데이터로 옮기기, 되돌리기, 다시 옮기기를 모두 해 보았습니다: [move-rehearsal.md](move-rehearsal.md) |
| 비용 비교 | `costs.local.md`: 저장소가 공개라서 커밋하지 않고 이 PC에만 둡니다. |

**먼저 볼 것:** Railway는 2027-01-01부터 `railway.toml`을 읽지 않는다고 안내합니다. 지금 서버를 켜는 명령이 그 파일에 있으므로, AWS 이전과 별개로 그 전에 확인해야 합니다. 방법은 [계획의 0단계](all-on-aws.md#6-order-of-steps)에 있습니다.

## Contents

| File | What |
|---|---|
| [database.md](database.md) | Sizes, versions, extensions, connections; what is measured and what is estimated |
| [measure_db.py](measure_db.py) | The read-only measurement script, reusable on production |
| [all-on-aws.md](all-on-aws.md) | The whole move: site, images, database, Make DB jobs, order of steps, who to tell |
| [cutover-checklist.md](cutover-checklist.md) | API and database switch in detail, and rollback |
| [move-rehearsal.md](move-rehearsal.md) | Both databases and the photos moved, moved back and moved again on one PC: times, checks, what a PC cannot tell |
| [`backend/aws-move/`](../../../backend/aws-move/README.md) | The scripts for it, for the rehearsal and the real move |
| `costs.local.md` | Seoul prices. Not committed: the repo is public |
| [`backend/Dockerfile.aws`](../../../backend/Dockerfile.aws) | API image, with its own `.dockerignore` |
| [`backend/compose.aws-local.yml`](../../../backend/compose.aws-local.yml) | Local trial: PostgreSQL 17 + pgvector, Redis, API |
| [`backend/compose.joined-local.yml`](../../../backend/compose.joined-local.yml), `backend/trial-*` | On top of it: both databases with separate logins, Make DB's loaders, made-up rows, HTTP checks |

## Local trial result

Server image alone, 2026-12-24. The trial together with Make DB is in
[joined-rehearsal.md](../2026-12-repo-merge/joined-rehearsal.md#6-container-trial).

- Image 873 MB as reported by Docker. Runs as a non-root user; contains no `.env`, tests or venv.
- Migrations applied on an empty PostgreSQL 17. `GET meta/roles/` 200, unauthenticated `admin/dashboard/version/` 401, a wrong `Host` header 400.
- Redis cache write and read worked; `hnsw.iterative_scan=strict_order` was active on the buildings connection.
- Against the development databases: 3 workers pre-warmed in about 7 s and held **585 MiB** (`docker stats`) when idle. Under load, and the server size that follows: [all-on-aws.md, section 9](all-on-aws.md#9-building-search-server-size).
- Backend suite against the image's own code and Python: 2,763 passed, 12 skipped, 0 failed. The image leaves the
  tests out, so they are copied in first: [commands](../2026-12-repo-merge/joined-rehearsal.md#the-same-suite-inside-the-api-image), run 2026-12-25.
- The tested image is x86. For ARM servers every Python dependency has a ready-made package, but the full ARM build was not finished here (over 11 minutes under emulation).
- `Dockerfile.aws` is deliberately not named `Dockerfile`: Railway
  [always builds from a `Dockerfile` it finds](https://docs.railway.com/config-as-code/reference), which would change the live build.
