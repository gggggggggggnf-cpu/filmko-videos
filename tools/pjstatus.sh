# tools/pjstatus.sh - best-effort pipeline status -> Firestore pjstatus/<id>
# Source this file. Needs: FIREBASE_SA (service account json), ID (item id).
# Then call: pjstatus <stage> <state> [reason] [reasonAr]
#   stage: fetch|enc|publish_ext|done   state: running|ok|failed
# Never aborts the calling job: every failure here is swallowed.
# shellcheck disable=SC2034

_pjs_token() {
  [ -n "${_PJS_TOK:-}" ] && [ "$(( $(date +%s) - ${_PJS_TOK_AT:-0} ))" -lt 3000 ] && return 0
  local sa_email sa_key now hdr pay sig
  sa_email="$(printf '%s' "$FIREBASE_SA" | jq -r .client_email 2>/dev/null)" || return 1
  sa_key="$(printf '%s' "$FIREBASE_SA" | jq -r .private_key 2>/dev/null)" || return 1
  PJS_PROJECT="$(printf '%s' "$FIREBASE_SA" | jq -r .project_id 2>/dev/null)"
  [ -n "$sa_email" ] && [ "$sa_email" != "null" ] || return 1
  now="$(date +%s)"
  hdr="$(printf '{"alg":"RS256","typ":"JWT"}' | openssl base64 -A | tr '+/' '-_' | tr -d '=')"
  pay="$(printf '{"iss":"%s","scope":"https://www.googleapis.com/auth/datastore","aud":"https://oauth2.googleapis.com/token","iat":%s,"exp":%s}' "$sa_email" "$now" "$((now+3600))" | openssl base64 -A | tr '+/' '-_' | tr -d '=')"
  printf '%s' "$sa_key" > /tmp/.pjs_key.pem
  sig="$(printf '%s.%s' "$hdr" "$pay" | openssl dgst -sha256 -sign /tmp/.pjs_key.pem 2>/dev/null | openssl base64 -A | tr '+/' '-_' | tr -d '=')"
  shred -u /tmp/.pjs_key.pem 2>/dev/null || rm -f /tmp/.pjs_key.pem
  _PJS_TOK="$(curl -sf -X POST https://oauth2.googleapis.com/token \
    -d "grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer&assertion=$hdr.$pay.$sig" | jq -r .access_token 2>/dev/null)"
  _PJS_TOK_AT="$(date +%s)"
  [ -n "$_PJS_TOK" ] && [ "$_PJS_TOK" != "null" ]
}

pjstatus() { # stage state [reason] [reasonAr]
  local stage="$1" state="$2" reason="${3:-}" reasonAr="${4:-}"
  [ -n "${FIREBASE_SA:-}" ] && [ -n "${ID:-${VID:-}}" ] || return 0
  local id="${ID:-$VID}"
  _pjs_token || { echo "pjstatus: auth failed (ignored)"; return 0; }
  local at; at="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  local fields mask
  fields="$(jq -n --arg s "$stage" --arg st "$state" --arg r "$reason" --arg ra "$reasonAr" --arg at "$at" --arg j "${JOB_ID:-}" --arg dp "${DOC_PATH:-}" --arg cm "${COMMIT:-}" --arg sc "${SRC:-}" '{
    stage:{stringValue:$s}, state:{stringValue:$st}, reason:{stringValue:$r},
    reasonAr:{stringValue:$ra}, at:{timestampValue:$at}}
    + (if $j != "" then {jobId:{stringValue:$j}} else {} end)
    + (if $dp != "" then {docPath:{stringValue:$dp}} else {} end)
    + (if $cm != "" then {commit:{stringValue:$cm}} else {} end)
    + (if $sc != "" then {src:{stringValue:$sc}} else {} end)')"
  mask='updateMask.fieldPaths=stage&updateMask.fieldPaths=state&updateMask.fieldPaths=reason&updateMask.fieldPaths=reasonAr&updateMask.fieldPaths=at'
  [ -n "${JOB_ID:-}" ] && mask="$mask&updateMask.fieldPaths=jobId"
  [ -n "${DOC_PATH:-}" ] && mask="$mask&updateMask.fieldPaths=docPath"
  [ -n "${COMMIT:-}" ] && mask="$mask&updateMask.fieldPaths=commit"
  [ -n "${SRC:-}" ] && mask="$mask&updateMask.fieldPaths=src"
  curl -sf -X PATCH \
    "https://firestore.googleapis.com/v1/projects/$PJS_PROJECT/databases/(default)/documents/pjstatus/$id?$mask" \
    -H "Authorization: Bearer $_PJS_TOK" -H 'Content-Type: application/json' \
    -d "{\"fields\":$fields}" >/dev/null 2>&1 \
    && echo "pjstatus: $stage/$state${reason:+ ($reason)}" || { echo "pjstatus: write failed (ignored)"; return 0; }
  # terminal states: update the queue job + chat (needs tools/job_done.mjs; skipped when absent)
  if { [ "$stage" = done ] && [ "$state" = ok ]; } || [ "$state" = failed ]; then
    if [ -f "$GITHUB_WORKSPACE/tools/job_done.mjs" ]; then
      FIREBASE_SA="$FIREBASE_SA" node "$GITHUB_WORKSPACE/tools/job_done.mjs" "$id" >/dev/null 2>&1 || true
    fi
  fi
  return 0
}
