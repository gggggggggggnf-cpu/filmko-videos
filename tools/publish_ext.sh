#!/usr/bin/env bash
# publish_ext.sh - move one encrypted filmko video from GitHub to external storage,
# verify copies, register it in Firestore, then delete it from GitHub.
# Never deletes anything from GitHub unless MIN_COPIES external copies are verified
# by re-downloading every file and comparing SHA-256. Plaintext never leaves the runner.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"

ID="${ID:?video id required}"          # e.g. mwznov84f5z
REPO="${REPO:?owner/repo required}"    # filmko-videos repo
TAG="v-$ID"
MIN_COPIES="${MIN_COPIES:-3}"
# EXT_TARGETS: one per line: provider|name|credential|base
#   (pixeldrain|hf|kdrive|pcloud|cloudinary|mediafire)
# EXT_DROP: providers to ignore even though the secret still lists them (comma list).
# EXT_EXTRA: extra target lines to append to EXT_TARGETS (same shape).
# FIREBASE_SA: service account JSON (main project). FIREBASE_PROJECT overrides project id.
# DRY_RUN=1: do everything except Firestore writes and GitHub deletion.

printf '%s' "$ID" | grep -Eq '^[a-z0-9]+$' || { echo "bad id"; exit 1; }
command -v gh >/dev/null && command -v jq >/dev/null \
  && command -v openssl >/dev/null && command -v python3 >/dev/null || { echo "missing tools"; exit 1; }

. "$SCRIPT_DIR/pjstatus.sh" 2>/dev/null || true
pjstatus publish_ext running

rm -rf work && mkdir work && cd work
gh release download "$TAG" -R "$REPO" -p "$ID-*.flk" -p "$ID.key" -p "$ID.key2" -p "$ID.mirrors.json" --clobber
shopt -s nullglob
flks=( "$ID"-*.flk )
[ "${#flks[@]}" -gt 0 ] || { pjstatus publish_ext failed upload_failed "مفيش ملفات مشفّرة جاهزة للنقل"; echo "no encrypted files in $TAG"; exit 1; }
[ -f "$ID.key" ] || { echo "missing wrapped key $ID.key"; exit 1; }

# Safety: refuse if any plaintext video is still on the release.
if gh release view "$TAG" -R "$REPO" --json assets -q '.assets[].name' | grep -Eq "^${ID}(-[0-9]+)?\.(mp4|mkv|avi|mov|webm)$"; then
  echo "ABORT: plaintext video still present on $TAG - encryption stage not complete"; exit 1
fi

echo "files: ${flks[*]}"
declare -A sha
for f in "${flks[@]}"; do sha["$f"]="$(sha256sum "$f" | cut -d' ' -f1)"; done

. "$SCRIPT_DIR/ext_lib.sh"

# ---- upload + verify per target ----
verified_targets=()
declare -A target_urls   # target -> space separated urls
# targets run in parallel (different hosts); inside a target files upload in parallel, except hf (one commit
# at a time), telegram (20 documents a minute per bot) and kdrive (the drive takes one upload at a time -
# three concurrent 25 MB uploads made every later kdrive copy fail while the upload itself worked)
mkdir -p res
run_target() { # provider name cred base -> writes res/<name>.ok + res/<name>.urls
  local tprov="$1" tname="$2" tcred="$3" tbase="$4" ok=1 i f got
  echo "== target $tname ($tprov) =="
  mkdir -p "res/$tname.u"
  if [ "$tprov" = hf ] || [ "$tprov" = telegram ] || [ "$tprov" = kdrive ]; then
    for i in "${!flks[@]}"; do
      upload_one "$tprov" "$tcred" "$tbase" "${flks[$i]}" > "res/$tname.u/$i" || { echo "  upload failed: ${flks[$i]}"; ok=0; break; }
    done
  else
    local pids=()
    for i in "${!flks[@]}"; do
      ( upload_one "$tprov" "$tcred" "$tbase" "${flks[$i]}" > "res/$tname.u/$i" ) &
      pids+=($!)
    done
    for pid in "${pids[@]}"; do wait "$pid" || ok=0; done
    [ "$ok" = 1 ] || echo "  upload failed on $tname"
  fi
  if [ "$ok" = 1 ]; then
    local vp=()
    for i in "${!flks[@]}"; do
      ( u="$(cat "res/$tname.u/$i")"
        case "$u" in tg://*|kd://*|mf://*)
          vprov=telegram; case "$u" in kd://*) vprov=kdrive ;; mf://*) vprov=mediafire ;; esac
          verify_one "$vprov" "$tcred" "$tbase" "$u" "${sha[${flks[$i]}]}" || { echo "  READ-BACK FAILED: $u"; exit 1; } ;;
        *)
          g="$(curl -sfL --max-time 900 "$u" | sha256sum | cut -d' ' -f1)" || { echo "  GET failed: $u"; exit 1; }
          [ "$g" = "${sha[${flks[$i]}]}" ] || { echo "  HASH MISMATCH: $u"; exit 1; } ;;
        esac ) &
      vp+=($!)
    done
    for pid in "${vp[@]}"; do wait "$pid" || ok=0; done
  fi
  if [ "$ok" = 1 ]; then
    for i in "${!flks[@]}"; do cat "res/$tname.u/$i"; done | tr '\n' ' ' > "res/$tname.urls"
    : > "res/$tname.ok"; echo "  VERIFIED $tname (${#flks[@]} files, hashes match)"
  else echo "  target $tname NOT verified - not counted, files left in place for forensics"; fi
}
tnames=(); tpids=()
while IFS='|' read -r tprov tname tcred tbase; do
  [ -n "${tprov:-}" ] && [ -n "${tcred:-}" ] && [ -n "${tbase:-}" ] || continue
  if [ "${HF_LANE:-0}" = 1 ] && [ "$tprov" = telegram ] && [ $(( $(printf '%s' "$ID" | cksum | cut -d' ' -f1) % 2 )) = 1 ] && printf '%s\n' "$(ext_targets_effective)" | grep -q '^hf|[^|]*|[^|]\+|'; then
    echo "== target $tname: HF lane for this work (odd id), telegram skipped =="; continue
  fi
  if provider_disabled "$tname"; then echo "== target $tname: disabled from the admin app, skipped =="; continue; fi
  run_target "$tprov" "$tname" "$tcred" "$tbase" &
  tpids+=($!); tnames+=("$tname")
done <<< "$(ext_targets_effective)"
for pid in "${tpids[@]}"; do wait "$pid" || true; done
for tname in "${tnames[@]}"; do
  if [ -f "res/$tname.ok" ]; then verified_targets+=("$tname"); target_urls["$tname"]="$(cat "res/$tname.urls")"; fi
done

echo "verified targets: ${#verified_targets[@]} (${verified_targets[*]:-none})"
if [ "${#verified_targets[@]}" -lt "$MIN_COPIES" ]; then
  pjstatus publish_ext failed verify_failed "النسخ الخارجية مش مكتملة أو فشلت في التحقق"
  echo "ABORT: need $MIN_COPIES verified copies, have ${#verified_targets[@]}. GitHub release untouched."
  exit 1
fi

# ---- build per-quality link maps (primary = first verified target, mirrors = rest) ----
primary="${verified_targets[0]}"
read -ra purls <<< "${target_urls[$primary]}"
# titles/episode docs keep NEUTRAL identity links: flk://<id>/<file>.flk
# (never a live URL; real copies live in vmirrors/{id}). The app maps both this
# form and the older GitHub /releases/download/ shape to the same identity.
declare -A play
for i in "${!flks[@]}"; do
  n="$(basename "${flks[$i]}" .flk)"; q="${n##*-}"
  play["$q"]="flk://$ID/${flks[$i]}"
done
# merge mirror urls into mirrors json (urls[i] always pairs with flks[i] - never derive the key from the URL)
# start empty: the GitHub mirror-repo urls in $ID.mirrors.json are deleted at cleanup below, so they must not be registered (they showed up as dead copies)
echo '{}' > mirrors_merged.json
for t in "${verified_targets[@]}"; do
  read -ra uu <<< "${target_urls[$t]}"
  for i in "${!flks[@]}"; do
    n="$(basename "${flks[$i]}" .flk)"; key="${n/-/_}"
    jq --arg k "$key" --arg v "${uu[$i]}" '.[$k] = ((.[$k] // []) + [$v] | unique)' mirrors_merged.json > m.json && mv m.json mirrors_merged.json
  done
done

qs="$(printf '%s\n' "${!play[@]}" | sort -n | tr '\n' ' ')"
maxq="$(printf '%s\n' "${!play[@]}" | sort -n | tail -1)"
echo "qualities: $qs (max $maxq)"

# Firestore field names: file suffix 2160 becomes play4k/dl4k, like the existing docs
fkey() { case "$1" in 2160) echo 4k ;; *) echo "$1" ;; esac; }
qlabel() { case "$1" in 480) echo "480p SD" ;; 720) echo "720p HD" ;; 1080) echo "1080p Full HD" ;; 1440) echo "1440p QHD" ;; 2160) echo "4K" ;; *) echo "$1p" ;; esac; }

if [ "${DRY_RUN:-0}" = "1" ]; then
  echo "DRY_RUN: skipping Firestore writes and GitHub deletion."
  jq . mirrors_merged.json
  exit 0
fi

# ---- Firestore auth (service account JWT -> access token) ----
SA="${FIREBASE_SA:?service account json required}"
sa_email="$(printf '%s' "$SA" | jq -r .client_email)"
sa_key="$(printf '%s' "$SA" | jq -r .private_key)"
PROJECT="${FIREBASE_PROJECT:-$(printf '%s' "$SA" | jq -r .project_id)}"
now="$(date +%s)"
b64() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
hdr="$(printf '{"alg":"RS256","typ":"JWT"}' | b64)"
pay="$(printf '{"iss":"%s","scope":"https://www.googleapis.com/auth/datastore","aud":"https://oauth2.googleapis.com/token","iat":%s,"exp":%s}' "$sa_email" "$now" "$((now+3600))" | b64)"
printf '%s' "$sa_key" > /tmp/sa_key.pem
sig="$(printf '%s.%s' "$hdr" "$pay" | openssl dgst -sha256 -sign /tmp/sa_key.pem | b64)"
shred -u /tmp/sa_key.pem 2>/dev/null || rm -f /tmp/sa_key.pem
TOKEN="$(curl -sf -X POST https://oauth2.googleapis.com/token \
  -d "grant_type=urn:ietf:params:oauth:grant-type:jwt-bearer&assertion=$hdr.$pay.$sig" | jq -r .access_token)"
[ -n "$TOKEN" ] && [ "$TOKEN" != "null" ] || { pjstatus publish_ext failed unknown "مشكلة في الاتصال بقاعدة البيانات"; echo "ABORT: firebase auth failed - GitHub release untouched"; exit 1; }

FS="https://firestore.googleapis.com/v1/projects/$PROJECT/databases/(default)/documents"
fspatch() { # path jsonfields
  curl -sf -X PATCH "$FS/$1" -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' -d "$2" >/dev/null
}

# target doc: titles/$TITLE_ID for movies, or a full DOC_PATH for series episodes
# (e.g. titles/<titleId>/episodes/s01e003 - then only quality + play/dl links are written)
# queue mode: DOC_PATH comes from the pjstatus doc written by fetch
if [ -z "${DOC_PATH:-}" ]; then
  DOC_PATH="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/pjstatus/$ID" | jq -r '.fields.docPath.stringValue // empty' 2>/dev/null || true)"
fi
if [ -n "${DOC_PATH:-}" ]; then
  printf '%s' "$DOC_PATH" | grep -Eq '^titles/[a-zA-Z0-9]+/episodes/[a-zA-Z0-9]+$'     || { echo "ABORT: bad doc_path '$DOC_PATH' - GitHub release untouched"; exit 1; }
  TARGET_DOC="$DOC_PATH"
  mask="updateMask.fieldPaths=quality"
  jqargs=(--arg ql "$(qlabel "$maxq")")
  jqprog='{quality:{stringValue:$ql}}'
else
  TITLE_ID="${TITLE_ID:-$ID}"
  TARGET_DOC="titles/$TITLE_ID"
  mask="updateMask.fieldPaths=published&updateMask.fieldPaths=quality&updateMask.fieldPaths=main"
  set --
  jqargs=(--arg ql "$(qlabel "$maxq")" --arg main "${play[$maxq]}")
  jqprog='{published:{booleanValue:true}, quality:{stringValue:$ql}, main:{stringValue:$main}}'
  # TMDb gate: a movie is published only with poster, name, year and type. Fill from TMDb first; if still incomplete the
  # work stays a draft (links are still written, nothing is deleted) and the reason is logged.
  PREGATED=""; gh release view "pg-$ID" -R "$REPO" >/dev/null 2>&1 && PREGATED=1 && echo "TMDb gate already passed at creation (pg-$ID): no Firestore read needed"
  if [ -z "$PREGATED" ] && command -v node >/dev/null 2>&1 && [ -n "${FIREBASE_SA:-}" ] && [ -n "${SEAL_KEY:-}" ]; then
    if ! node "$SCRIPT_DIR"/title_audit.mjs --gate "$TITLE_ID" >/tmp/gate.log 2>&1; then
      node "$SCRIPT_DIR"/backfill_titles.mjs "$TITLE_ID" 2>&1 | tail -6 || true
      grc=0; node "$SCRIPT_DIR"/title_audit.mjs --gate "$TITLE_ID" >/tmp/gate.log 2>&1 || grc=$?
      if [ "$grc" = 3 ]; then
        echo "GATE REJECT: $TITLE_ID stays a draft, incomplete TMDb data: $(grep -o 'miss=.*' /tmp/gate.log | head -1)"
        mask="updateMask.fieldPaths=quality&updateMask.fieldPaths=main"
        jqprog='{quality:{stringValue:$ql}, main:{stringValue:$main}}'
      fi
    fi
  fi
  if [ -n "${NAME:-}" ]; then
    jqargs+=(--arg nm "$NAME")
    jqprog="$jqprog + {\"name\":{stringValue:\$nm}}"
    mask="$mask&updateMask.fieldPaths=name"
  fi
fi
for q in $(printf '%s\n' "${!play[@]}" | sort -n); do
  fk="$(fkey "$q")"
  jqargs+=(--arg "u$fk" "${play[$q]}")
  jqprog="$jqprog + {\"play$fk\":{stringValue:\$u$fk}, \"dl$fk\":{stringValue:\$u$fk}}"
  mask="$mask&updateMask.fieldPaths=play$fk&updateMask.fieldPaths=dl$fk"
done
PARENT_TITLE="$(printf '%s' "$TARGET_DOC" | cut -d/ -f2)"

# guard 1: the parent title must exist. Firestore happily creates a subcollection under a
# missing document, which is how 13 episodes ended up registered under a title that was not
# there and could never be listed or played.
pcode="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "$FS/titles/$PARENT_TITLE")"
if [ "$pcode" = 429 ]; then echo "parent title check skipped: reads are 429 (the title was created by the guard before its episodes were queued)"
elif [ "$pcode" != 200 ]; then
  pjstatus publish_ext failed missing_title "العنوان الأب مش موجود في قاعدة البيانات — مفيش تسجيل لينك يتيم"
  echo "ABORT: parent title titles/$PARENT_TITLE is missing - not registering an orphan copy"
  exit 1
fi
[ "$pcode" = 200 ] && echo "parent title titles/$PARENT_TITLE present"

# guard 2: the mirror record is written BEFORE the play link and must hold a real url.
# A done episode whose vmirrors record does not exist is a false success: it carries a
# flk:// link that can never resolve.
mfields="$(jq -c '{fields: (to_entries | map({key, value: {arrayValue: {values: (.value | map({stringValue: .}))}}}) | from_entries)}' mirrors_merged.json)"
fspatch "vmirrors/$ID" "$mfields"
mcode="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "$FS/vmirrors/$ID")"
mcount="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/vmirrors/$ID" | jq '[.fields // {} | .[] | .arrayValue.values // [] | .[] | .stringValue | select(startswith("http") or startswith("tg://") or startswith("kd://") or startswith("mf://"))] | length' 2>/dev/null || echo 0)"
if [ "$mcode" = 429 ]; then mcount=1; echo "vmirrors read-back skipped (reads 429); the write itself returned success"; fi
[ "${mcount:-0}" -ge 1 ] || {
  pjstatus publish_ext failed no_mirror "مفيش نسخة متسجلة في vmirrors — مش هيتعلّم خلص"
  echo "ABORT: vmirrors/$ID holds no url - refusing to write a play link"
  exit 1
}
echo "vmirrors/$ID verified: $mcount url(s) before the play link"

fields="$(jq -n "${jqargs[@]}" "$jqprog")"
fspatch "$TARGET_DOC?$mask" "{\"fields\":$fields}"
# published works sort first in every install: the app lists titles by plain createdAt (newest 30/60), and drafts made at
# claim time fill the first page. Published titles get a createdAt 10 days ahead, so old installs show them all too.
case "$mask" in *published*) fspatch "$TARGET_DOC?updateMask.fieldPaths=createdAt" "{\"fields\":{\"createdAt\":{\"integerValue\":\"$(( $(date +%s) * 1000 + 864000000 ))\"}}}" && echo "createdAt bumped (published first)" || echo "WARN: createdAt bump failed" ;; esac

# series: the first finished episode makes the (hidden) title visible; later episodes just appear under it.
if [ -n "${DOC_PATH:-}" ] && command -v node >/dev/null 2>&1 && [ -n "${FIREBASE_SA:-}" ] && [ -n "${SEAL_KEY:-}" ] && ! node "$SCRIPT_DIR"/title_audit.mjs --gate "$PARENT_TITLE" >/tmp/gate.log 2>&1; then
  node "$SCRIPT_DIR"/backfill_titles.mjs "$PARENT_TITLE" 2>&1 | tail -6 || true
  if ! node "$SCRIPT_DIR"/title_audit.mjs --gate "$PARENT_TITLE" >/tmp/gate.log 2>&1; then echo "GATE REJECT: series $PARENT_TITLE stays hidden, incomplete TMDb data: $(grep -o 'miss=.*' /tmp/gate.log | head -1)"; DOC_PATH_GATED=1; fi
fi
if [ -n "${DOC_PATH:-}" ] && [ -z "${DOC_PATH_GATED:-}" ]; then
  fspatch "titles/$PARENT_TITLE?updateMask.fieldPaths=published" '{"fields":{"published":{"booleanValue":true}}}' \
    && echo "series title titles/$PARENT_TITLE published=true" || echo "WARN: could not publish series title"
  fspatch "titles/$PARENT_TITLE?updateMask.fieldPaths=createdAt" "{\"fields\":{\"createdAt\":{\"integerValue\":\"$(( $(date +%s) * 1000 + 864000000 ))\"}}}" || true
fi

# rd (full release date yyyy-MM-dd from TMDb) on movie title docs: only when its
# year matches the doc's existing year field; absent/mismatch -> leave it out.
if [ -z "${DOC_PATH:-}" ] && [ -n "${TMDB_KEY:-}" ] && [ -n "${NAME:-}" ]; then
  rd="$(curl -sf --get "https://api.themoviedb.org/3/search/movie" \
        --data-urlencode "api_key=$TMDB_KEY" --data-urlencode "query=$NAME" \
        | jq -r '.results[0].release_date // empty' | cut -c1-10 || true)"
  if printf '%s' "$rd" | grep -Eq '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'; then
    docyear="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/$TARGET_DOC" | jq -r '.fields.year.stringValue // .fields.year.integerValue // empty' || true)"
    if [ -n "$docyear" ] && [ "${rd:0:4}" = "$docyear" ]; then
      fspatch "$TARGET_DOC?updateMask.fieldPaths=rd" "{\"fields\":{\"rd\":{\"stringValue\":\"$rd\"}}}" \
        && echo "rd set: $rd" || echo "rd write skipped (patch failed)"
    else
      echo "rd skipped: tmdb year ${rd:0:4} != doc year '$docyear'"
    fi
  fi
fi

# plain poster (public TMDb image url only) for the QR/download page; the name stays sealed. Not fatal.
if [ -z "${DOC_PATH:-}" ] && [ -n "${FIREBASE_SA:-}" ] && [ -n "${SEAL_KEY:-}" ] && command -v node >/dev/null 2>&1; then
  node "$SCRIPT_DIR"/poster_plain.mjs "$TITLE_ID" 2>&1 | tail -2 || echo "poster_plain skipped"
fi

# vkeys doc: the app needs the RAW 32-byte AES key as base64 in k (not the wrapped blob).
# Keep an existing valid k; otherwise unwrap $ID.key with the secrets/enc RSA-3072
# private key (RSA-OAEP SHA-256). Fail loudly if a 32-byte key cannot be produced.
existing_k="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/vkeys/$ID" | jq -r '.fields.k.stringValue // empty' || true)"
k_b64=""
KEY2_OK=""
if { [ -z "$existing_k" ] || [ "$(printf '%s' "$existing_k" | base64 -d 2>/dev/null | wc -c)" != "32" ]; } && [ -s "$ID.key2" ] && [ -n "${SEAL_KEY:-}" ]; then
  k2hex="$(openssl enc -d -aes-256-cbc -pbkdf2 -pass env:SEAL_KEY -base64 -A -in "$ID.key2" 2>/dev/null || true)"
  if printf '%s' "$k2hex" | grep -Eq '^[0-9a-f]{64}$'; then
    k_b64="$(printf '%s' "$k2hex" | python3 -c 'import sys,base64; sys.stdout.write(base64.b64encode(bytes.fromhex(sys.stdin.read())).decode())')"
    fspatch "vkeys/$ID?updateMask.fieldPaths=k&updateMask.fieldPaths=at" \
      "{\"fields\":{\"k\":{\"stringValue\":\"$k_b64\"},\"at\":{\"timestampValue\":\"$(date -u +%FT%TZ)\"}}}" && KEY2_OK=1 && echo "vkeys/$ID written from key2 (no secrets/enc read)"
    unset k_b64 k2hex
  fi
fi
if [ -n "$KEY2_OK" ]; then :
elif [ -n "$existing_k" ] && [ "$(printf '%s' "$existing_k" | base64 -d 2>/dev/null | wc -c)" = "32" ]; then
  echo "vkeys/$ID: existing k valid (32 bytes) - kept"
else
  enc_key_b64="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/secrets/enc" | secrets_key "secrets/enc")"
  [ -n "$enc_key_b64" ] || { echo "ABORT: secrets/enc private key unreadable - GitHub release untouched"; exit 1; }
  printf '%s' "$enc_key_b64" | base64 -d > /tmp/enc_priv.der 2>/dev/null
  openssl pkey -inform DER -in /tmp/enc_priv.der -out /tmp/enc_priv.pem 2>/dev/null
  chmod 600 /tmp/enc_priv.der /tmp/enc_priv.pem
  if ! base64 -d "$ID.key" 2>/dev/null | openssl pkeyutl -decrypt -inkey /tmp/enc_priv.pem \
      -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 -out /tmp/raw_key.bin 2>/dev/null; then
    shred -u /tmp/enc_priv.der /tmp/enc_priv.pem 2>/dev/null || rm -f /tmp/enc_priv.der /tmp/enc_priv.pem
    echo "ABORT: could not unwrap $ID.key with RSA-OAEP SHA-256 - GitHub release untouched"; exit 1
  fi
  shred -u /tmp/enc_priv.der /tmp/enc_priv.pem 2>/dev/null || rm -f /tmp/enc_priv.der /tmp/enc_priv.pem
  [ "$(wc -c < /tmp/raw_key.bin)" = "32" ] || { shred -u /tmp/raw_key.bin 2>/dev/null || rm -f /tmp/raw_key.bin; echo "ABORT: unwrapped key is not 32 bytes - GitHub release untouched"; exit 1; }
  k_b64="$(base64 -w0 /tmp/raw_key.bin)"
  shred -u /tmp/raw_key.bin 2>/dev/null || rm -f /tmp/raw_key.bin
  fspatch "vkeys/$ID?updateMask.fieldPaths=k&updateMask.fieldPaths=at" \
    "{\"fields\":{\"k\":{\"stringValue\":\"$k_b64\"},\"at\":{\"timestampValue\":\"$(date -u +%FT%TZ)\"}}}"
  unset k_b64
fi
# post-write check: the stored k must decode to exactly 32 bytes
vcode="$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "$FS/vkeys/$ID")"
got_len="$(curl -sf -H "Authorization: Bearer $TOKEN" "$FS/vkeys/$ID" | jq -r '.fields.k.stringValue // empty' | base64 -d 2>/dev/null | wc -c || true)"
if [ "$vcode" = 429 ] && [ -n "$KEY2_OK" ]; then got_len=32; echo "vkeys read-back skipped (reads 429); write from key2 succeeded"; fi
[ "$got_len" = "32" ] || { echo "ABORT: post-write check failed - vkeys/$ID.k does not decode to 32 bytes"; exit 1; }
echo "vkeys/$ID verified: k decodes to 32 bytes"

echo "Firestore updated: $TARGET_DOC vkeys/$ID vmirrors/$ID"

# ---- moved registry: record the id BEFORE anything leaves GitHub ----
# A release that leaves GitHub with no line in moved.txt is a hole: mirror_sync restores .flk files
# from the mirror repos and the object store by tag, so it would put this id straight back, and
# health_check only sweeps the ids it can read here. So this write gates the deletion below, the
# same way MIN_COPIES gates the Firestore write.
gh release view moved -R "$REPO" >/dev/null 2>&1 || gh release create moved -R "$REPO" -t moved -n "ids moved to external storage" --prerelease >/dev/null 2>&1 || true
rm -f moved.txt moved_back.txt
for i in 1 2 3 4 5 6; do
  gh release download moved -R "$REPO" -p moved.txt -O moved.txt --clobber >/dev/null 2>&1 && break
  sleep $((3 + i * 10))
done
# a registry that has never been written has no moved.txt asset: that is the normal first run, not a
# read failure (the old code treated it as one and silently recorded nothing at all)
[ -f moved.txt ] || { : > moved.txt; echo "moved.txt: registry has no asset yet - starting a new one"; }
grep -qxF "$ID" moved.txt 2>/dev/null || echo "$ID" >> moved.txt
moved_ok=0
for i in 1 2 3 4 5 6; do
  gh release upload moved moved.txt -R "$REPO" --clobber >/dev/null 2>&1
  gh release download moved -R "$REPO" -p moved.txt -O moved_back.txt --clobber >/dev/null 2>&1 || { rm -f moved_back.txt; sleep $((3 + i * 10)); continue; }
  missing=0
  while IFS= read -r line; do
    [ -n "$line" ] && ! grep -qxF "$line" moved_back.txt && missing=1
  done < moved.txt
  if [ "$missing" = 0 ]; then moved_ok=1; break; fi
  # union-merge: a concurrent publish for another id must not lose entries
  cat moved_back.txt >> moved.txt; sort -u moved.txt -o moved.txt; sleep 2
done
rm -f moved_back.txt
if [ "$moved_ok" != 1 ]; then
  pjstatus publish_ext failed unknown "سجل النقل moved.txt ما اتسجلش - الفيديو لسه على GitHub"
  echo "ABORT: moved.txt does not list $ID after 3 tries - GitHub release untouched (mirror_sync would resurrect it)"
  exit 1
fi
echo "moved.txt: $ID recorded (registry now $(grep -c . moved.txt) ids)"

# ---- delete from GitHub ONLY now (primary + every mirror repo) ----
for f in "${flks[@]}" "$ID.key" "$ID.mirrors.json"; do
  gh release delete-asset "$TAG" "$f" -R "$REPO" -y >/dev/null 2>&1 &
done
wait || true
gh release delete "$TAG" -R "$REPO" -y --cleanup-tag || true
if [ -n "${MIRROR_REPOS:-}" ]; then
  while IFS='=' read -r mr mt; do
    [ -n "$mr" ] && [ -n "$mt" ] || continue
    GH_TOKEN="$mt" gh release delete "$TAG" -R "$mr" -y --cleanup-tag >/dev/null 2>&1 || true
    echo "mirror $mr cleaned"
  done <<< "$MIRROR_REPOS"
fi
node "$SCRIPT_DIR"/warm_heads.mjs "$ID" 2>&1 | tail -2 || echo "warm skipped (the 6-hourly warm_heads run will do it)"
pjstatus done ok
gh release delete "pg-$ID" -R "$REPO" -y --cleanup-tag >/dev/null 2>&1 || true
echo "done: $ID moved off GitHub to ${verified_targets[*]}"
