#!/usr/bin/env bash
# ext_lib.sh - shared external-storage adapter for filmko pipelines.
# EXT_TARGETS lines: provider|name|credential|base
#   pixeldrain| <api key>    | https://pixeldrain.com/api
#   hf        | <write token>| <owner>/<dataset-repo>   (public dataset, encrypted blobs only)
#   kdrive    | <api token>  | <drive_id>
#   telegram  | <bot tokens> | <chat id>   (one token, a comma list, or a JSON array)
#
# gitlab is gone on purpose: it answers 401 to a client with no token, so while it was a target it
# was the app's FIRST source for every quality and every play paid a failed request before falling
# through. EXT_DROP names providers to ignore (comma list, matched against both the provider and the
# name column) so a target can be retired without rewriting the EXT_TARGETS secret; EXT_EXTRA
# appends target lines (same provider|name|credential|base shape) the secret does not carry.
ext_targets_effective() { # -> the EXT_TARGETS lines this run may use
  local line p n drop=" ${EXT_DROP:-} "
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    p="${line%%|*}"; n="$(printf '%s' "$line" | cut -d'|' -f2)"
    case "$drop" in
      *" $p "*) echo "ext_targets: dropped provider $p" >&2; continue ;;
      *" $n "*) echo "ext_targets: dropped target $n ($p)" >&2; continue ;;
    esac
    printf '%s\n' "$line"
  done <<< "${EXT_TARGETS:-}"
  # telegram bots the admin app holds (secrets/exttargets): every enabled row, with all of its
  # tokens, so a bot added, replaced or switched off in the app's upload tab changes this run
  # without touching a secret. When the app has rows, they replace the EXT_EXTRA telegram line.
  local tgl=""
  if [ -n "${FIREBASE_SA:-}" ] && [ -n "${SEAL_KEY:-}" ] && command -v node >/dev/null 2>&1 && [ -f tools/tg_bots.mjs ]; then
    tgl="$(node tools/tg_bots.mjs 2>/dev/null || true)"
  fi
  if [ -n "$tgl" ]; then
    printf '%s\n' "$tgl"
    printf '%s\n' "${EXT_EXTRA:-}" | grep -v '^telegram|' || true
  else
    [ -n "${EXT_EXTRA:-}" ] && printf '%s\n' "$EXT_EXTRA"
  fi
  return 0
}

ext_public_url() { # provider base filename -> canonical public url for hf
  case "$1" in
    hf)     printf '%s\n' "https://huggingface.co/datasets/$2/resolve/main/$3" ;;
  esac
}

# Direct public URLs for private-API providers are produced at upload time by
# upload_one itself (pcloud publink, kdrive share link, mediafire link),
# so ext_public_url has no static form for them.

# admin-app provider toggle: hub/provider_state { <name>: false } disables a target (cached per run)
_DISABLED_CACHE=""
provider_disabled() { # name -> 0 if disabled
  if [ -z "$_DISABLED_CACHE" ]; then
    _DISABLED_CACHE="$(python3 - <<'PYX' 2>/dev/null
import json, os, time, urllib.request, urllib.parse
import jwt
try:
    k = json.loads(os.environ["FIREBASE_SA"]); now = int(time.time())
    a = jwt.encode({"iss": k["client_email"], "scope": "https://www.googleapis.com/auth/datastore",
                    "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3000}, k["private_key"], algorithm="RS256")
    d = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": a}).encode()
    t = json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", d)))["access_token"]
    u = "https://firestore.googleapis.com/v1/projects/%s/databases/(default)/documents/hub/provider_state" % k["project_id"]
    doc = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"Authorization": "Bearer " + t}), timeout=20))
    print(" ".join(n for n, v in doc.get("fields", {}).items() if v.get("booleanValue") is False))
except Exception:
    pass
PYX
)"
    [ -z "$_DISABLED_CACHE" ] && _DISABLED_CACHE="~none~"
  fi
  case " $_DISABLED_CACHE " in *" $1 "*) return 0 ;; *) return 1 ;; esac
}

# ---- sealed secrets: a doc whose payload is a _c field sealed with SEAL_KEY ----
# The key never sits in a plain field any more, so a reader that asks for .fields.key reads
# nothing and a publish cannot unwrap the video key at all.
secrets_key() { # docPath -> the secret value on stdout, diagnostics on stderr
  node -e '
const crypto = require("crypto");
const docPath = process.argv[1];
let buf = "";
process.stdin.on("data", (d) => (buf += d)).on("end", () => {
  let doc = {};
  try { doc = JSON.parse(buf || "{}"); } catch (e) { console.error("secrets " + docPath + ": unreadable doc"); process.exit(2); }
  const sealed = (doc.fields && doc.fields._c && doc.fields._c.stringValue) || "";
  const SEAL = process.env.SEAL_KEY || "";
  if (!sealed.startsWith("1.1.")) { console.error("secrets " + docPath + ": no sealed payload in _c"); process.exit(2); }
  if (!SEAL) { console.error("secrets " + docPath + ": SEAL_KEY is not set"); process.exit(3); }
  const raw = Buffer.from(sealed.slice(4).replace(/-/g, "+").replace(/_/g, "/"), "base64");
  const iv = raw.subarray(0, 12), tag = raw.subarray(raw.length - 16), ct = raw.subarray(12, raw.length - 16);
  let pt = null;
  for (const aad of [docPath, docPath.split("/").pop()]) {
    try {
      const d = crypto.createDecipheriv("aes-256-gcm", Buffer.from(SEAL, "base64"), iv);
      d.setAAD(Buffer.from(aad, "utf8")); d.setAuthTag(tag);
      pt = JSON.parse(Buffer.concat([d.update(ct), d.final()]).toString("utf8"));
      break;
    } catch (e) { pt = null; }
  }
  if (!pt) { console.error("secrets " + docPath + ": cannot unseal with this SEAL_KEY"); process.exit(4); }
  const v = pt.key || pt.priv || "";
  if (!v) { console.error("secrets " + docPath + ": unsealed but has no key/priv field (has: " + Object.keys(pt).join(",") + ")"); process.exit(5); }
  process.stdout.write(v);
});' "$1"
}

# ---- telegram: one bot+chat is allowed 20 documents a minute, and a 429 names its own wait ----
# Every upload goes through tg_doc so a publish of a long video neither trips the limit nor hammers
# Telegram when it does. Reads (getFile + download) are not rate limited the same way.
_TG_WIN_T0=0
_TG_WIN_N=0
# A telegram target's credential is one bot token, a comma separated list, or a JSON array. N tokens
# mean N separate 20-documents-a-minute buckets and N upload streams, and the manifest records which
# bot owns each part so reads go back to the bot that can serve them.
tg_tokens() { # cred -> one token per line
  case "$1" in
    \[*) printf '%s' "$1" | jq -r '.[]' ;;
    *,*) printf '%s\n' "$1" | tr ',' '\n' ;;
    *)   printf '%s\n' "$1" ;;
  esac
}

tg_doc() { # bot_token chat_id file name -> file_id on stdout
  local tok="$1" chat="$2" f="$3" name="$4" now resp ok ra try maxtry="${TG_TRIES:-14}" desc
  for try in $(seq 1 "$maxtry"); do
    now="$(date +%s)"
    if [ "$_TG_WIN_T0" = 0 ] || [ $((now - _TG_WIN_T0)) -ge 60 ]; then _TG_WIN_T0="$now"; _TG_WIN_N=0; fi
    if [ "$_TG_WIN_N" -ge "${TG_WIN_MAX:-18}" ]; then
      sleep $(( 61 - (now - _TG_WIN_T0) )); _TG_WIN_T0="$(date +%s)"; _TG_WIN_N=0
    fi
    _TG_WIN_N=$((_TG_WIN_N + 1))
    resp="$(curl -sS --max-time 1800 -F "chat_id=$chat" -F "document=@$f;filename=$name" \
      "https://api.telegram.org/bot$tok/sendDocument" 2>/dev/null)" || resp=""
    ok="$(printf '%s' "$resp" | jq -r '.ok // false' 2>/dev/null)"
    if [ "$ok" = true ]; then printf '%s\n' "$(printf '%s' "$resp" | jq -r '.result.document.file_id')"; return 0; fi
    ra="$(printf '%s' "$resp" | jq -r '.parameters.retry_after // 0' 2>/dev/null)"
    # telegram sometimes reports the wait only in the description ("retry after 8"), even with error 400
    if [ "$ra" = 0 ] || [ -z "$ra" ] || [ "$ra" = null ]; then
      desc="$(printf '%s' "$resp" | jq -r '.description // ""' 2>/dev/null)"
      ra="$(printf '%s' "$desc" | grep -oiE 'retry after [0-9]+' | grep -oE '[0-9]+' | head -n1)"
    fi
    # backoff with jitter: the server's wait (or an exponential guess) plus 1-5 s, so parallel runs do not retry in step
    case "$ra" in ''|null|0) ra=$(( 3 * try )) ;; esac
    [ "$ra" -gt 120 ] 2>/dev/null && ra=120
    sleep $(( ra + 1 + RANDOM % 5 ))
  done
  echo "telegram: sendDocument failed: $(printf '%s' "$resp" | head -c 200 | tr -d '\r\n')" >&2
  return 1
}

tg_get() { # bot_token file_id dest -> downloads through the bot API (a bot can only read its own files)
  # getFile can answer 400 "temporarily unavailable" right after an upload or under parallel reads, so
  # both steps are retried with a growing wait before the read is declared failed.
  local tok="$1" fid="$2" dest="$3" j path try w
  for try in 1 2 3 4 5 6; do
    j="$(curl -sS --max-time 120 "https://api.telegram.org/bot$tok/getFile?file_id=$(printf '%s' "$fid" | jq -sRr @uri)" 2>/dev/null)" || j=""
    if [ "$(printf '%s' "$j" | jq -r '.ok // false' 2>/dev/null)" = true ]; then
      path="$(printf '%s' "$j" | jq -r '.result.file_path')"
      if curl -sS -f --max-time 1800 -o "$dest" "https://api.telegram.org/file/bot$tok/$path" 2>/dev/null; then return 0; fi
    else
      w="$(printf '%s' "$j" | jq -r '.parameters.retry_after // 0' 2>/dev/null)"; case "$w" in ''|null|0) w=$((try * 5)) ;; esac
      [ "$w" -gt 60 ] 2>/dev/null && w=60
      [ "$try" -lt 6 ] && sleep "$w"
      continue
    fi
    [ "$try" -lt 6 ] && sleep $((try * 3))
  done
  echo "telegram: getFile refused after retries: $(printf '%s' "$j" | head -c 160 | tr -d '\r\n')" >&2
  return 1
}

tg_stat() { # bot_token file_id -> prints the file size telegram holds for that id (getFile only, no download)
  local j try sz ra
  for try in 1 2 3 4 5 6 7 8 9 10 11 12; do
    j="$(curl -sS --max-time 60 "https://api.telegram.org/bot$1/getFile?file_id=$(printf '%s' "$2" | jq -sRr @uri)" 2>/dev/null)" || j=""
    if [ "$(printf '%s' "$j" | jq -r '.ok // false' 2>/dev/null)" = true ]; then
      sz="$(printf '%s' "$j" | jq -r '.result.file_size // empty')"; [ -n "$sz" ] && { printf '%s\n' "$sz"; return 0; }
    fi
    # 429: wait exactly what telegram asks (many publishes share the same bots), plus jitter
    ra="$(printf '%s' "$j" | jq -r '.parameters.retry_after // empty' 2>/dev/null)"
    case "$ra" in ''|*[!0-9]*) ra=$((try * 2)) ;; esac
    [ "$ra" -gt 90 ] && ra=90
    sleep $((ra + RANDOM % 4))
  done
  return 1
}

# verify_one <provider> <cred> <base> <ref> <expected sha256> -> 0 when the bytes behind the ref hash
# to expected. HTTP providers are verified by publish_ext.sh with a plain GET; a telegram ref has no
# URL at all, so its bytes are read back through the bot API and hashed here - manifest first, then
# every part in order, exactly the way the app assembles it.
verify_one() {
  local prov="$1" cred="$2" base="$3" ref="$4" want="$5" tail tmpd man cnt i fid psize psha pbot h n _t
  case "$prov" in
    telegram)
      tail="${ref##*/}"
      tmpd="$(mktemp -d)" || return 1
      local -a toks=()
      while IFS= read -r _t; do [ -n "$_t" ] && toks+=("$_t"); done < <(tg_tokens "$cred")
      [ "${#toks[@]}" -ge 1 ] || { rm -rf "$tmpd"; echo "  telegram: no bot token" >&2; return 1; }
      if [ "${tail#m:}" != "$tail" ]; then
        man="$tmpd/manifest.json"
        # the manifest is always bot 0's: the worker resolves the ref itself with bot index 0
        tg_get "${toks[0]}" "${tail#m:}" "$man" || { rm -rf "$tmpd"; echo "  telegram: manifest unreadable" >&2; return 1; }
        cnt="$(jq -r '.parts | length' "$man" 2>/dev/null)"
        [ "${cnt:-0}" -ge 1 ] 2>/dev/null || { rm -rf "$tmpd"; echo "  telegram: manifest has no parts" >&2; return 1; }
        # fast check (default): every part must exist on telegram with the exact size the manifest records (getFile,
        # 8 at a time, nothing downloaded), and the manifest plus the first, middle and last part are read back
        # in full and hashed. TG_VERIFY_FULL=1 restores the full read-back of every part.
        if [ "${TG_VERIFY_FULL:-0}" != 1 ]; then
          local -a vpids=(); local sample=" 0 $((cnt / 2)) $((cnt - 1)) " vbad="$tmpd/bad"
          for i in $(seq 0 $((cnt - 1))); do
            fid="$(jq -r ".parts[$i].file_id" "$man")"; psize="$(jq -r ".parts[$i].size" "$man")"
            pbot="$(jq -r ".parts[$i].bot // 0" "$man")"; [ "$pbot" -lt "${#toks[@]}" ] 2>/dev/null || pbot=0
            (
              n="$(tg_stat "${toks[$pbot]}" "$fid")" && [ "$n" = "$psize" ] || { echo "part $((i+1)) size ${n:-?} != $psize" >> "$vbad"; exit 1; }
              case "$sample" in *" $i "*)
                psha="$(jq -r ".parts[$i].sha256 // empty" "$man")"
                tg_get "${toks[$pbot]}" "$fid" "$tmpd/p$i" || { echo "part $((i+1)) unreadable" >> "$vbad"; exit 1; }
                [ "$(stat -c%s "$tmpd/p$i")" = "$psize" ] || { echo "part $((i+1)) bad size" >> "$vbad"; exit 1; }
                { [ -z "$psha" ] || [ "$(sha256sum "$tmpd/p$i" | awk '{print $1}')" = "$psha" ]; } || { echo "part $((i+1)) sha mismatch" >> "$vbad"; exit 1; } ;;
              esac
            ) &
            vpids+=($!)
            if [ "${#vpids[@]}" -ge 8 ]; then wait "${vpids[0]}" 2>/dev/null; vpids=("${vpids[@]:1}"); fi
          done
          wait
          if [ -s "$vbad" ]; then echo "  telegram: $(head -n1 "$vbad")" >&2; rm -rf "$tmpd"; return 1; fi
          rm -rf "$tmpd"; return 0
        fi
        for i in $(seq 0 $((cnt - 1))); do
          fid="$(jq -r ".parts[$i].file_id" "$man")"
          psize="$(jq -r ".parts[$i].size" "$man")"
          psha="$(jq -r ".parts[$i].sha256 // empty" "$man")"
          pbot="$(jq -r ".parts[$i].bot // 0" "$man")"
          [ "$pbot" -lt "${#toks[@]}" ] 2>/dev/null || pbot=0
          tg_get "${toks[$pbot]}" "$fid" "$tmpd/p$i" || { rm -rf "$tmpd"; echo "  telegram: part $((i+1)) unreadable on bot $pbot" >&2; return 1; }
          n="$(stat -c%s "$tmpd/p$i")"
          [ "$n" = "$psize" ] || { rm -rf "$tmpd"; echo "  telegram: part $((i+1)) is $n bytes, manifest says $psize" >&2; return 1; }
          if [ -n "$psha" ]; then
            h="$(sha256sum "$tmpd/p$i" | awk '{print $1}')"
            [ "$h" = "$psha" ] || { rm -rf "$tmpd"; echo "  telegram: part $((i+1)) sha mismatch" >&2; return 1; }
          fi
        done
        h="$( { for i in $(seq 0 $((cnt - 1))); do cat "$tmpd/p$i"; done; } | sha256sum | awk '{print $1}')"
      else
        tg_get "${toks[0]}" "$tail" "$tmpd/whole" || { rm -rf "$tmpd"; echo "  telegram: file unreadable" >&2; return 1; }
        h="$(sha256sum "$tmpd/whole" | awk '{print $1}')"
      fi
      rm -rf "$tmpd"
      [ "$h" = "$want" ] && return 0
      echo "  telegram: read-back sha $h != expected $want" >&2; return 1 ;;
    kdrive)
      # kd://<drive>/<file id>: the api download endpoint is the only way to the bytes, and it needs
      # the token. curl on the ref itself fails, which is how every kdrive copy used to read as
      # unverified and never counted toward the gate.
      tmpd="$(mktemp -d)" || return 1
      local kd_d kd_f
      kd_d="$(printf '%s' "$ref" | cut -d/ -f3)"; kd_f="$(printf '%s' "$ref" | cut -d/ -f4)"
      # -L: the api download endpoint answers 302 to the real file, so without it curl saves nothing
      if ! curl -sS -fL --max-time 1800 -H "Authorization: Bearer $cred" \
          -o "$tmpd/f" "https://api.infomaniak.com/2/drive/$kd_d/files/$kd_f/download"; then
        rm -rf "$tmpd"; echo "  kdrive: read-back failed for $ref" >&2; return 1
      fi
      h="$(sha256sum "$tmpd/f" | awk '{print $1}')"
      rm -rf "$tmpd"
      [ "$h" = "$want" ] && return 0
      echo "  kdrive: read-back sha $h != expected $want" >&2; return 1 ;;
    *) return 2 ;;
  esac
}

# ext_probe_ref provider cred ref -> 0 when the copy is still there. Cheap check (metadata only, no
# full download) for the providers whose refs are not plain URLs, so a sweep does not have to hash a
# whole film to know its copy exists.
ext_probe_ref() {
  local prov="$1" cred="$2" ref="$3" d f fid j t
  case "$prov" in
    kdrive)
      d="$(printf '%s' "$ref" | cut -d/ -f3)"; f="$(printf '%s' "$ref" | cut -d/ -f4)"
      curl -sf --max-time 60 -H "Authorization: Bearer $cred" \
        "https://api.infomaniak.com/2/drive/$d/files/$f" >/dev/null ;;
    telegram)
      fid="${ref##*/}"; [ "${fid#m:}" != "$fid" ] && fid="${fid#m:}"
      for t in $(tg_tokens "$cred"); do
        j="$(curl -sS --max-time 60 "https://api.telegram.org/bot$t/getFile?file_id=$(printf '%s' "$fid" | jq -sRr @uri)" 2>/dev/null)"
        [ "$(printf '%s' "$j" | jq -r '.ok // false' 2>/dev/null)" = true ] && return 0
      done
      return 1 ;;
    *) return 2 ;;
  esac
}

upload_one() { # provider cred base file -> prints public url
  local prov="$1" cred="$2" base="$3" f="$4" resp fid
  case "$prov" in
    pixeldrain)
      resp="$(curl -sf -u ":$cred" -F "file=@$f" "$base/file")" || return 1
      fid="$(printf '%s' "$resp" | jq -r .id)"; [ -n "$fid" ] && [ "$fid" != null ] || return 1
      printf '%s\n' "$base/file/$fid" ;;
    hf)
      python3 - "$cred" "$base" "$f" <<'PY' || return 1
import sys
from huggingface_hub import HfApi
tok, repo, path = sys.argv[1], sys.argv[2], sys.argv[3]
HfApi(token=tok).upload_file(path_or_fileobj=path, path_in_repo=path.split("/")[-1],
                             repo_id=repo, repo_type="dataset")
PY
      printf '%s\n' "https://huggingface.co/datasets/$base/resolve/main/$(basename "$f")" ;;
    pcloud) # cred=token base=https://eapi.pcloud.com ; publink download url
      resp="$(curl -sf --retry 2 --retry-delay 3 -F "file=@$f" \
        "$base/uploadfile?auth=$cred&folderid=0&filename=$(basename "$f")&nopartial=1")" || return 1
      fid="$(printf '%s' "$resp" | jq -r '.metadata[0].fileid // empty')"; [ -n "$fid" ] || return 1
      local pcode
      pcode="$(curl -sf "$base/getfilepublink?auth=$cred&fileid=$fid" | jq -r '.code // empty')"; [ -n "$pcode" ] || return 1
      resp="$(curl -sf "$base/getpublinkdownload?auth=$cred&code=$pcode")" || return 1
      printf '%s\n' "$(printf '%s' "$resp" | jq -r '.hosts[0] as $h | .path as $p | "https://" + $h + $p')" ;;
    kdrive) # cred=api token base=drive_id ; no tokenless direct url: register kd://drive/fileid, storage_care resolves via API
      resp="$(curl -sf --retry 2 --retry-delay 3 -X POST -H "Authorization: Bearer $cred" -H 'Content-Type: application/octet-stream' \
        --data-binary @"$f" "https://api.infomaniak.com/2/drive/$base/upload?directory_id=1&file_name=$(basename "$f" | jq -sRr @uri)&total_size=$(stat -c%s "$f")")" || return 1
      fid="$(printf '%s' "$resp" | jq -r '.data.id // empty')"; [ -n "$fid" ] || return 1
      printf '%s\n' "kd://$base/$fid" ;;
    cloudinary) # cred=api_key:api_secret base=cloud_name ; signed raw upload, direct url
      local ck cs ts sig pub
      ck="${cred%%:*}"; cs="${cred#*:}"; [ "$ck" != "$cs" ] || { echo "cloudinary cred must be key:secret" >&2; return 1; }
      ts="$(date +%s)"; pub="filmko/$ID/$(basename "$f" | tr -c 'A-Za-z0-9._-' '_')"
      sig="$(printf 'public_id=%s&timestamp=%s%s' "$pub" "$ts" "$cs" | openssl dgst -sha1 -hex | awk '{print $NF}')"
      resp="$(curl -sf --retry 2 --retry-delay 3 -F "file=@$f" -F "public_id=$pub" -F "timestamp=$ts" -F "api_key=$ck" -F "signature=$sig" \
        "https://api.cloudinary.com/v1_1/$base/raw/upload")" || return 1
      printf '%s\n' "$(printf '%s' "$resp" | jq -r '.secure_url // empty')" ;;
    telegram) # cred=bot token(s) base=chat_id ; 18 MiB parts + a manifest -> tg://<chat>/m:<manifest fid>
      # The bot API serves at most 20 MB per getFile, so a whole video can never be fetched back in one
      # piece. Every part is uploaded as its own document and hashed, a manifest is uploaded last, and
      # the ref points at the manifest; the worker and the app assemble the parts in order.
      # A file that fits in one document gets a plain tg://<chat>/<fid> ref instead.
      local sz tmpd part n=0 parts_json whole psha psz bi nb k
      local -a toks=()
      while IFS= read -r _t; do [ -n "$_t" ] && toks+=("$_t"); done < <(tg_tokens "$cred")
      nb="${#toks[@]}"
      [ "$nb" -ge 1 ] || { echo "telegram: no bot token" >&2; return 1; }
      sz="$(stat -c%s "$f")" || return 1
      [ "$sz" -gt 0 ] || { echo "telegram: empty file" >&2; return 1; }
      if [ "$sz" -le 18874368 ]; then
        # a single document is read back by the worker with bot 0, so bot 0 uploads it
        fid="$(tg_doc "${toks[0]}" "$base" "$f" "$(basename "$f")")" || { echo "telegram: upload failed" >&2; return 1; }
        printf '%s\n' "tg://$base/$fid"
        return 0
      fi
      tmpd="$(mktemp -d)" || return 1
      split -b 18874368 -d -a 3 "$f" "$tmpd/p." || { rm -rf "$tmpd"; echo "telegram: split failed" >&2; return 1; }
      # every bot uploads its own parts in parallel (each bot has its own 20-documents-a-minute bucket, so N bots
      # are N times faster); a part a bot could not send is retried on the other bots afterwards
      local -a parts=("$tmpd"/p.*)
      local total="${#parts[@]}" b idx pn
      mkdir -p "$tmpd/r"
      # N concurrent upload streams (TG_STREAMS, default 4) even with one bot: the 17 minute per film was one sequential
      # stream (each part waits for the previous); the per-bot 20/min bucket is shared by dividing the window cap
      local ns="${TG_STREAMS:-32}"; [ "$ns" -ge "$nb" ] || ns="$nb"; [ "$ns" -le "$total" ] || ns="$total"
      export TG_WIN_MAX=$(( 18 * nb / ns )); [ "$TG_WIN_MAX" -ge 1 ] || TG_WIN_MAX=1
      for ((b = 0; b < ns; b++)); do
        (
          for ((idx = b; idx < total; idx += ns)); do
            pn="$(basename "$f").p$(printf '%03d' "$idx")"
            fid="$(TG_TRIES=6 tg_doc "${toks[$((b % nb))]}" "$base" "${parts[$idx]}" "$pn")" || break
            printf '%s' "$fid" > "$tmpd/r/$idx.fid"; printf '%s' "$((b % nb))" > "$tmpd/r/$idx.bot"
          done
        ) &
      done
      wait
      for ((idx = 0; idx < total; idx++)); do
        [ -s "$tmpd/r/$idx.fid" ] && continue
        pn="$(basename "$f").p$(printf '%03d' "$idx")"
        k=0
        while [ "$k" -lt "$nb" ]; do
          bi=$(( (idx + 1 + k) % nb ))
          fid="$(TG_TRIES=$([ "$k" -lt $((nb - 1)) ] && echo 4 || echo 14) tg_doc "${toks[$bi]}" "$base" "${parts[$idx]}" "$pn")" \
            && { printf '%s' "$fid" > "$tmpd/r/$idx.fid"; printf '%s' "$bi" > "$tmpd/r/$idx.bot"; break; }
          k=$((k + 1))
        done
        [ -s "$tmpd/r/$idx.fid" ] || { rm -rf "$tmpd"; echo "telegram: part $((idx + 1)) upload failed on all $nb bots" >&2; return 1; }
      done
      parts_json=""
      for ((idx = 0; idx < total; idx++)); do
        fid="$(cat "$tmpd/r/$idx.fid")"; bi="$(cat "$tmpd/r/$idx.bot")"
        psha="$(sha256sum "${parts[$idx]}" | awk '{print $1}')"
        psz="$(stat -c%s "${parts[$idx]}")"
        parts_json="${parts_json:+$parts_json,}{\"i\":$((idx + 1)),\"bot\":$bi,\"file_id\":\"$fid\",\"size\":$psz,\"sha256\":\"$psha\"}"
      done
      whole="$(sha256sum "$f" | awk '{print $1}')"
      mf="$tmpd/$(basename "$f").tgmanifest.json"
      printf '{"v":2,"name":"%s","size":%s,"part":18874368,"sha256":"%s","bots":%s,"parts":[%s],"at":%s}' \
        "$(basename "$f")" "$sz" "$whole" "$nb" "$parts_json" "$(date +%s)000" > "$mf"
      fid="$(tg_doc "${toks[0]}" "$base" "$mf" "$(basename "$f").tgmanifest.json")" \
        || { rm -rf "$tmpd"; echo "telegram: manifest upload failed" >&2; return 1; }
      rm -rf "$tmpd"
      printf '%s\n' "tg://$base/m:$fid" ;;
    mediafire) # cred=email:app_id:api_key:password (password last, may contain colons) ; mf://<quickkey> ref, direct_download resolved at probe time
      local mf_em mf_rest mf_aid mf_key mf_pw mf_sig mf_tok mf_ukey mf_i
      mf_em="${cred%%:*}"; mf_rest="${cred#*:}"
      mf_aid="${mf_rest%%:*}"; mf_rest="${mf_rest#*:}"
      mf_key="${mf_rest%%:*}"; mf_pw="${mf_rest#*:}"
      mf_sig="$(printf '%s%s%s%s' "$mf_em" "$mf_pw" "$mf_aid" "$mf_key" | openssl dgst -sha1 -hex | awk '{print $NF}')"
      mf_tok="$(curl -sf --get "https://www.mediafire.com/api/1.5/user/get_session_token.php" \
        --data-urlencode "email=$mf_em" --data-urlencode "password=$mf_pw" \
        -d "application_id=$mf_aid" -d "signature=$mf_sig" -d "token_version=1" -d "response_format=json" \
        | jq -r '.response.session_token // empty')"; [ -n "$mf_tok" ] || return 1
      resp="$(curl -sf --retry 2 --retry-delay 3 -F "Filedata=@$f" \
        "https://www.mediafire.com/api/1.5/upload/simple.php?session_token=$mf_tok&response_format=json")" || return 1
      mf_ukey="$(printf '%s' "$resp" | jq -r '.response.doupload.key // empty')"; [ -n "$mf_ukey" ] || return 1
      fid=""
      for mf_i in $(seq 1 15); do
        fid="$(curl -sf "https://www.mediafire.com/api/1.5/upload/poll_upload.php?key=$mf_ukey&session_token=$mf_tok&response_format=json" \
          | jq -r '.response.doupload.file.quickkey // empty')"
        [ -n "$fid" ] && break
        sleep 3
      done
      if [ -z "$fid" ]; then # poll lag fallback: root listing by name
        fid="$(curl -sf "https://www.mediafire.com/api/1.5/folder/get_content.php?folder_key=myfiles&content_type=files&session_token=$mf_tok&response_format=json" \
          | jq -r --arg n "$(basename "$f")" '[.response.folder_content.files // [] | .[] | select(.filename==$n)] | .[0].quickkey // empty')"
      fi
      [ -n "$fid" ] || return 1
      printf '%s\n' "mf://$fid" ;;
    *) echo "unknown provider $prov" >&2; return 1 ;;
  esac
}

# pixeldrain file id from its URL (last path segment)
pd_id_from_url() { basename "$1"; }
