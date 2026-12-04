# tools/selfheal.sh — الحارس الذاتي لكل workflow.
# كل run بيسجّل النسخة اللي اشتغل عليها، ولو main فيه كود أحدث بيعيد تشغيل نفسه على الأحدث
# ويوقف النسخة القديمة. ولو الـrun فشل بيعيد نفسه على آخر main بمحاولات محدودة. من غير تدخل يدوي.
#   . tools/selfheal.sh
#   selfheal_start  <workflow-file>     # أول خطوة بعد الcheckout
#   selfheal_on_fail <workflow-file>    # آخر خطوة بـ if: failure()

sh_short() { printf '%s' "${1:-}" | cut -c1-7; }

sh_main_sha() { gh api "repos/${GITHUB_REPOSITORY}/commits/main" --jq .sha 2>/dev/null | head -1; }

sh_dispatch() { # $1 = workflow file — نفس المدخلات على آخر main
  local wf="$1" k v args=()
  if [ -n "${SH_INPUTS:-}" ]; then
    while IFS=$'\t' read -r k v; do
      [ -n "$k" ] || continue
      args+=(-f "$k=$v")
    done < <(printf '%s' "$SH_INPUTS" | jq -r 'to_entries[]|select(.value != null and .value != "")|"\(.key)\t\(.value)"' 2>/dev/null)
  fi
  gh workflow run "$wf" -R "$GITHUB_REPOSITORY" --ref main "${args[@]}" 2>&1 | tail -2
}

selfheal_start() { # $1 = workflow file
  local wf="$1" run_sha main_sha
  run_sha="$(printf '%s' "${GITHUB_SHA:-}" | cut -c1-40)"
  echo "run commit: $(sh_short "$run_sha")"
  [ -n "${GITHUB_STEP_SUMMARY:-}" ] && printf '**نسخة الكود:** `%s`\n' "$(sh_short "$run_sha")" >> "$GITHUB_STEP_SUMMARY" 2>/dev/null
  [ -n "${GITHUB_ENV:-}" ] && echo "COMMIT=$(sh_short "$run_sha")" >> "$GITHUB_ENV" 2>/dev/null
  main_sha="$(sh_main_sha)"
  [ -n "$main_sha" ] || { echo "cannot read main sha, continuing"; return 0; }
  if [ "${main_sha:0:7}" != "${run_sha:0:7}" ]; then
    echo "stale code: this run is on $(sh_short "$run_sha"), main is $(sh_short "$main_sha")"
    if sh_dispatch "$wf"; then echo "re-dispatched on main — this stale run stops here"; exit 0; fi
    echo "re-dispatch failed, continuing on the old code"
  else
    echo "on latest main ($(sh_short "$main_sha"))"
  fi
}

selfheal_on_fail() { # $1 = workflow file
  local wf="$1" n run_sha main_sha
  run_sha="$(sh_short "${GITHUB_SHA:-}")"; main_sha="$(sh_short "$(sh_main_sha)")"
  n="$(gh run list -R "$GITHUB_REPOSITORY" -w "$wf" -L 20 --json createdAt --jq '[.[]|select(.createdAt > ((now-3600)|todate))]|length' 2>/dev/null || echo 99)"
  case "$n" in ''|*[!0-9]*) n=99 ;; esac
  if [ "$n" -ge 4 ]; then echo "already $n runs in the last hour — not re-dispatching (loop guard)"; return 0; fi
  echo "failed on $run_sha (main $main_sha) — re-dispatching on main, attempt $((n+1))/4"
  sh_dispatch "$wf" || echo "re-dispatch failed"
}
