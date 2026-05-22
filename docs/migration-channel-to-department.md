# Migration: `--channel <alias>` → `--department <alias>`

Spec 021 (released in 0.6.2) standardises the alias-receiving option
across the `tube-scout` CLI. The old `--channel <alias>` option is now
a deprecated alias for `--department <alias>`; both work in 0.6.2 but
only `--department` survives the 0.7.0 release.

This guide is the one-page playbook for migrating cron jobs, CI
scripts, operator runbooks, and shared shell wrappers in a single
sitting. Body is English; a Korean summary lives at the end for the
operator who reads the file on the shared admin host.

---

## Why the rename

`--channel` overloaded *two* domain concepts in the same command line:

1. The department alias (`nursing`, `nutrition`, …) used as the
   `data/<alias>/` directory prefix.
2. The YouTube channel ID (`UC…22 chars`) that the alias points at.

The new vocabulary keeps `--department` for the alias and reserves
`--channel-id` for the YouTube-side identifier (see "`--channel-id` is
unrelated" below).

---

## Old → New command mapping

The five commands the operator hits most often, drawn from the actual
nursing-pilot runbook. The same rewrite applies to every command that
exposes an alias option — when in doubt, run the command with
`--help` and read the option summary.

| Old (deprecated, removed in 0.7.0) | New (use this from 0.6.2 on) |
|---|---|
| `tube-scout collect ingest --channel nursing --takeout-dir takeouts/nursing/` | `tube-scout collect ingest --department nursing --takeout-dir takeouts/nursing/` |
| `tube-scout collect videos --channel nursing` | `tube-scout collect videos --department nursing` |
| `tube-scout analyze retention --channel nursing` | `tube-scout analyze retention --department nursing` |
| `tube-scout content embed --channel nursing` | `tube-scout content embed --department nursing` |
| `tube-scout reuse analyze --channel nursing` | `tube-scout reuse analyze --department nursing` |
| `tube-scout reuse status --channel nursing` | `tube-scout reuse status --department nursing` |
| `tube-scout auth --channel nursing` | `tube-scout auth --department nursing` |

Both columns continue to produce byte-identical artefacts in 0.6.2.

---

## Suppressing the deprecation warning in automation

The old form emits a single-line deprecation warning to `stderr` on
every invocation. If your cron jobs or CI scripts treat `stderr`
output as a failure, suppress the warning while you migrate:

```bash
TUBE_SCOUT_NO_DEPRECATION_WARN=1 tube-scout collect ingest --channel nursing ...
```

Or pass the global `--quiet` flag:

```bash
tube-scout collect ingest --channel nursing --quiet ...
```

Both knobs suppress *only* the deprecation warning — other
operator-facing log lines remain. Use either knob as a stopgap; the
sustainable fix is the rename in the table above.

---

## Removal schedule

The `--channel` alias is **removed in 0.7.0**. Migrate before
upgrading past 0.6.2. Once 0.7.0 lands, `--channel` raises
`typer.BadParameter` immediately and the suppression knobs above stop
working (there is no warning to suppress when the option no longer
exists).

---

## `--channel-id` is unrelated

The `--channel-id` option (used by `admin add-department` and
`admin update-department`) takes a YouTube channel ID (not a department alias).
It is the `UC…22 character` string returned by the YouTube Data API
when you authenticate as the channel owner — not the alias you choose
locally (`nursing`, `nutrition`, …).

The `--channel-id` option name is *not* changing in this release — only
the `--channel` alias is renamed to `--department`. See the FR-006
disambiguation text in `tube-scout admin add-department --help` and in
`tube-scout doctor` for the same wording from the live CLI surface.

---

## External automation checklist

Walk this checklist for every host that runs `tube-scout`:

- [ ] cron jobs / CI scripts: `grep -rn 'tube-scout .* --channel ' .` —
      review each hit and decide rename vs. suppression knob.
- [ ] Shared scripts in `/usr/local/bin/`, `~/bin/`, and any operator
      `scripts/` directory: same grep.
- [ ] Documentation under non-tracked locations (Confluence, Notion,
      Slack canvases, README files inside private forks): confirm the
      `--channel` examples have been updated.
- [ ] Operator training materials: update screenshots and example
      output that show `--channel`.
- [ ] If any item above contains `--channel`, plan the rename before
      upgrading to 0.7.0 (`--channel` is hard-removed at that point).

---

## Korean summary (운영자용)

`tube-scout` 0.6.2 부터 학과 alias 를 받는 옵션이 **`--channel <alias>` →
`--department <alias>` 로 표준 변경**됩니다. 0.6.2 에서는 두 표기가 모두 작동
하지만 0.7.0 에서 `--channel` 은 영구 제거됩니다. cron / CI 스크립트는
0.7.0 업그레이드 전에 위 대응표 대로 일괄 치환하고, 단기적으로 stderr 경고를
끄려면 `TUBE_SCOUT_NO_DEPRECATION_WARN=1` 또는 글로벌 `--quiet` 플래그를
사용하세요. `--channel-id` 옵션 (`admin add-department` 전용) 은 학과 alias
가 아니라 YouTube 측 채널 ID (`UC…22자`) 를 받는 옵션으로, 본 spec 의 rename
대상이 아닙니다 — 본 가이드의 "`--channel-id` is unrelated" 단락을 참고하세요.
