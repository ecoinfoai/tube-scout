# 마이그레이션 가이드: `TUBE_SCOUT_CHANNEL_ID_*` → `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_*`

> **대상 버전**: tube-scout 0.7.0
> **상위 문서**: `docs/migration-channel-to-department.md` (CLI 옵션 rename)
> **관련 spec**: spec 024 Phase 7 (FR-030 / FR-031 / FR-033~035)

spec 021 이 CLI 옵션을 `--channel` → `--department` 로 통일했고,
spec 024 (0.7.0) 가 그 어휘 정합을 환경변수·DB 컬럼·legacy registry
까지 확장합니다. 본 가이드는 **운영자(학과 / DX 센터)** 가
0.6.x → 0.7.0 업그레이드 시 점검해야 할 항목을 한 페이지로 정리합니다.

> 0.7.0 한 번의 breaking 릴리스 안에 모든 rename 이 통합되어 있습니다.
> 0.7.1 부터는 옛 환경변수 fallback 도 제거됩니다 — 본 문서의 §5
> 일정에 맞춰 미리 환경변수만 rename 해 두시면 0.7.1 업그레이드는
> 무중단으로 진행됩니다.

---

## 1. 환경변수 rename 대응표

학과(alias) 별 YouTube 채널 ID 를 가리키는 환경변수 이름이
바뀝니다. **개념(채널 ID)·값(`UC...`)·소비 코드 경로 모두 동일** —
이름만 명시적으로 길어집니다.

| 옛 이름 (0.6.x) | 새 이름 (0.7.0+) | 비고 |
|---|---|---|
| `TUBE_SCOUT_CHANNEL_ID_NURSING` | `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING` | 학과 alias `nursing` |
| `TUBE_SCOUT_CHANNEL_ID_PHYSIO` | `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_PHYSIO` | 학과 alias `physio` |
| `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` | `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>` | 일반 형식 |

> `--channel-id` 라는 *CLI 옵션* 은 spec 021 closure 시점부터
> "YouTube channel ID (not a department alias)" 의 단일 표준 의미로
> 정해져 있습니다 — 그것과 본 환경변수의 이름이 의미적으로 정합
> 되도록 한 변경입니다.

0.7.0 부터 새 이름이 **우선** 사용되며, 옛 이름이 설정되어 있으면
한 줄의 stderr 경고와 함께 fallback 으로 사용됩니다:

```
env var TUBE_SCOUT_CHANNEL_ID_NURSING is deprecated;
rename to TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING (0.7.1 정식 제거)
```

---

## 2. agenix `secrets.nix` rename 절차

학과 별 환경변수가 agenix 로 관리된다면, `secrets.nix` 항목 이름을
바꿔 줍니다. 예시:

**Before (0.6.x)**:

```nix
{
  "TUBE_SCOUT_CHANNEL_ID_NURSING.age".publicKeys = [ host_keys ];
}
```

**After (0.7.0)**:

```nix
{
  "TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING.age".publicKeys = [ host_keys ];
}
```

암호화된 ageinx 파일도 같은 이름으로 rename:

```bash
mv secrets/TUBE_SCOUT_CHANNEL_ID_NURSING.age \
   secrets/TUBE_SCOUT_YOUTUBE_CHANNEL_ID_NURSING.age
```

NixOS systemd 서비스 등 환경변수 injection 지점도 같은 이름으로
업데이트. 새 이름이 export 되면 0.7.0 의 fallback warning 도
사라집니다.

---

## 3. SQLite v9 자동 마이그레이션

`channel_metadata` 테이블의 `channel_id` 컬럼이
`youtube_channel_id` 로 rename 됩니다. 마이그레이션은 **자동** 으로,
다음 명령 실행 시점에 idempotent 하게 적용됩니다:

```bash
tube-scout reuse analyze --department <alias>
tube-scout reuse status   --department <alias>
```

추가 작업 불필요. spec 023 이 도입한 v7 stamp 위에 spec 024 가
v9 stamp 를 추가로 기록하므로, 마이그레이션 적용 여부는 다음으로
확인:

```bash
sqlite3 data/<alias>/02_analyze/content/content_reuse.db \
  "SELECT spec, version FROM _schema_version;"
# 기대 출력:
#   spec-023|v1
#   spec-024|v1
```

---

## 4. `channels.json` legacy registry 정식 제거 안내

spec 020 이 `~/.config/tube-scout/tokens/departments.json` 을
단일 권위 registry 로 cutover 한 이후, `channels.json` 은
호환성 보존 용도로만 남아 있었습니다. spec 024 (0.7.0) 부터:

- **두 파일이 모두 존재** 하는 경우: `tube-scout` 가 한국어 정보
  메시지를 한 줄 stderr 로 출력합니다 —
  > `channels.json 은 0.7.0 부터 사용 안 함 — departments.json 으로 마이그레이션 완료. 옛 파일 안전하게 제거 가능.`
  
  이 시점부터 `channels.json` 의 내용은 더 이상 읽히지 않습니다.
- **`channels.json` 만 존재** 하는 경우 (옛날 설치 업그레이드):
  spec 020 의 one-shot 마이그레이션이 여전히 실행되어
  `departments.json` 을 자동 생성합니다 (기존 동작 보존).

위 정보 메시지를 보면, 다음과 같이 안전하게 옛 파일을 제거할 수
있습니다:

```bash
# 1. 백업 (롤백 보험)
cp ~/.config/tube-scout/tokens/channels.json \
   ~/.config/tube-scout/tokens/channels.json.bak

# 2. 제거
rm ~/.config/tube-scout/tokens/channels.json

# 3. 후속 실행에서 stderr 메시지가 사라졌는지 확인
tube-scout admin list
```

---

## 5. 0.7.1 시점 fallback 제거 일정

| 항목 | 0.7.0 (현재) | 0.7.1 |
|---|---|---|
| `TUBE_SCOUT_YOUTUBE_CHANNEL_ID_<ALIAS>` | 우선 사용 | 우선 사용 |
| `TUBE_SCOUT_CHANNEL_ID_<ALIAS>` (옛 이름) | stderr warning + fallback | **정식 제거** (KeyError) |
| `--channel <alias>` CLI 옵션 | `Use --department instead` error | 동일 |
| `channels.json` (legacy registry) | 한국어 정보 메시지 | 동일 (제거하지 않아도 무해) |
| SQLite `channel_metadata.youtube_channel_id` | 권위 컬럼 | 권위 컬럼 |

0.7.1 업그레이드 전에 §2 의 agenix rename 만 완료해 두면, 0.7.1
업그레이드 시점에는 추가 작업이 필요 없습니다.

---

## 6. 자동화 점검 체크리스트

운영 자동화 스크립트(cron / systemd / Nix module / CI workflow)
에서 옛 환경변수·옛 CLI 옵션을 참조하는 곳이 있는지 한 번에 점검:

```bash
# 옛 env var 이름이 남아 있는 자동화 스크립트 찾기
grep -rn "TUBE_SCOUT_CHANNEL_ID_" \
    /etc/nixos/ scripts/ ops/ ci/

# 옛 CLI 옵션이 남아 있는 자동화 스크립트 찾기
grep -rn "tube-scout.*--channel " scripts/ ops/ ci/
```

발견되는 즉시 새 이름 / 새 옵션으로 갱신하시면 0.7.1 까지의
모든 fallback 제거에 한 번에 대응됩니다.

---

## 7. 관련 문서

- `docs/migration-channel-to-department.md` — CLI 옵션 rename 가이드 (spec 021).
- `specs/024-reuse-enrichment-cleanup/spec.md` — FR-028 ~ FR-035 원문.
- `specs/024-reuse-enrichment-cleanup/contracts/doctor_probe_extension.md`
  — `tube-scout doctor` 의 main `.venv` lean 검증 (FR-034).
