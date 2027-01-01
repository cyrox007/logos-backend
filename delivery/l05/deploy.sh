#!/bin/bash
# L05 future operator only. This template has no manifest or delivery commit yet.
set -Eeuo pipefail
umask 077
set +x
# All validation uses assertions; never permit inherited Python optimization.
export PYTHONOPTIMIZE=0
[[ ${LOGOS_L05_APPLY:-} = YES ]] || { echo 'LOGOS_L05_NOT_AUTHORIZED'; exit 2; }
PAYLOAD=$(cd "$(dirname "$0")" && pwd -P)
[[ -f $PAYLOAD/manifest.json && ! -L $PAYLOAD/manifest.json ]] || { echo 'LOGOS_L05_NOT_SEALED'; exit 2; }
G=$(readlink -f "${1:?backend git directory}"); DELIVERY=${2:?pinned verified delivery commit}
F=/home/projects/logos/frontend
OLD=/home/projects/logos/releases/l04-bad25e9a-8fd6d259
O=/var/www/logos/releases/l04-bad25e9a-8fd6d259
CUR=/var/www/logos/current
P=/etc/systemd/system/logos-public.service.d/90-l01-release.conf
E=/etc/systemd/system/logos-editor.service.d/90-l01-release.conf
N=/etc/nginx/snippets/logos-editor.conf; NP=/etc/nginx/snippets/logos-public-api.conf
PU=logos-public.service; EU=logos-editor.service
PG=/usr/lib/postgresql/14/bin; SOCK=/var/run/postgresql; DB=logos_public; PGPORT=5432; PP=18742; EP=18743
RUNTIME=/root/logos-l03-runtime.env
[[ $(id -u) = 0 && -f $RUNTIME && ! -L $RUNTIME && $(stat -c %u "$RUNTIME") = 0 ]]
mode=$(stat -c %a "$RUNTIME"); (( (8#$mode & 077) == 0 ))
[[ $G = /home/projects/logos/backend && $DELIVERY =~ ^[0-9a-f]{40}$ ]]
# Same protected L04 host/domain; no private route read from stale environment.
read_runtime(){ set +u; source "$RUNTIME"; set -u; printf '%s\n%s\n' "${DEPLOY_HOST:-}" "${DEPLOY_DOMAIN:-}"; }
mapfile -t runtime < <(read_runtime)
[[ ${#runtime[@]} = 2 ]]
HOST=${runtime[0]}; DOMAIN=${runtime[1]}; unset runtime
[[ -n $HOST && $(hostname) = "$HOST" && $DOMAIN =~ ^[a-z0-9][a-z0-9.-]+$ ]]
BASE="https://$DOMAIN"; H=(curl -sS --max-time 15 --resolve "$DOMAIN:443:127.0.0.1")
# Data lines, never source/eval manifest. Require full hashes and exact current trees.
mapfile -t manifest < <(python3 "$PAYLOAD/prepare.py" info --payload "$PAYLOAD")
[[ ${#manifest[@]} = 10 ]]
BACKEND=${manifest[0]}; BTREE=${manifest[1]}; BCH=${manifest[2]}; BCI=${manifest[3]}
FRONTEND=${manifest[4]}; FTREE=${manifest[5]}; FCH=${manifest[6]}; FCI=${manifest[7]}; TAG=${manifest[8]}; ASSETBYTES=${manifest[9]}
unset manifest
for sha in "$BACKEND" "$BTREE" "$BCH" "$FRONTEND" "$FTREE" "$FCH"; do [[ $sha =~ ^[0-9a-f]{40}$ ]];done
[[ "$BCI" =~ ^[0-9]+$ && "$FCI" =~ ^[0-9]+$ && "$ASSETBYTES" =~ ^[0-9]+$ ]]
test "$TAG" = "l05-${BACKEND:0:8}-${FRONTEND:0:8}"
R=/home/projects/logos/releases/$TAG; U=/var/www/logos/releases/$TAG
exec 9>/run/lock/logos-l05-deploy.lock; flock -n 9
test ! -e "$R"; test ! -e "$U"
test -d "$OLD/backend"; test -d "$O"; test -L "$CUR"; test "$(readlink -f "$CUR")" = "$O"
# The delivery is the Git-pinned child of the reviewed source commit. Working
# checkouts are not modified; exact archives only.
test "$(git -C "$G" rev-parse "$DELIVERY^1")" = "$BACKEND"
test "$(git -C "$G" rev-list --parents -n1 "$DELIVERY" | wc -w)" = 2
git -C "$G" diff --name-only "$BACKEND" "$DELIVERY" | awk 'BEGIN{n=0} {if($0 !~ /^delivery\/l05\//)exit 1;n++} END{if(!n)exit 1}'
for f in deploy.sh prepare.py manifest.json;do
 git -C "$G" show "$DELIVERY:delivery/l05/$f" | cmp -s - "$PAYLOAD/$f"
done
for spec in "$G main $BACKEND $BTREE $BCH" "$F master $FRONTEND $FTREE $FCH";do
  read -r repo ref head tree cih <<<"$spec"
  git -C "$repo" fetch --no-tags origin "refs/heads/$ref"
  git -C "$repo" merge-base --is-ancestor "$head" FETCH_HEAD
  git -C "$repo" merge-base --is-ancestor "$cih" "$head"
  test "$(git -C "$repo" rev-parse "$head^{tree}")" = "$tree"
  test "$(git -C "$repo" rev-parse "$cih^{tree}")" = "$tree"
done
ci(){ curl -fsS --max-time 20 "https://api.github.com/repos/$1/actions/runs/$2" | python3 -c 'import json,sys;r=json.load(sys.stdin);assert r["status"]=="completed" and r["conclusion"]=="success" and r["head_sha"]==sys.argv[1]' "$3"; }
ci cyrox007/logos-backend "$BCI" "$BCH"
ci cyrox007/logos-frontend "$FCI" "$FCH"
for f in "$P" "$E" "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env; do test -f "$f";done
for u in "$PU" "$EU";do systemctl is-active --quiet "$u";test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD/backend";done
# No Nginx transformation. Require the exact existing dynamic public-first gate.
grep -Fq '@logos_editor_candidate' "$N"
grep -Fq 'error_page 404 = @logos_editor_candidate;' "$N"
grep -Fq "proxy_pass http://127.0.0.1:$PP;" "$N"
grep -Fq "proxy_pass http://127.0.0.1:$EP;" "$N"
for x in pg_dump pg_restore psql createdb dropdb;do "$PG/$x" --version | grep -q ' 14\.';done
ro(){ runuser -u postgres -- env PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=300000 -c work_mem=2MB -c max_parallel_workers_per_gather=0 -c timezone=UTC' "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -At "$@"; }
ROLE=$(ro -d "$DB" -c 'SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()')
[[ $ROLE =~ ^[A-Za-z0-9_]+$ ]];test "$(ro -d "$DB" -c "SELECT current_setting('listen_addresses')")" = localhost
test "$(ro -d postgres -c "SELECT count(*) FROM pg_roles WHERE rolname='$ROLE' AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb")" = 1
test "$(ro -d "$DB" -c "SELECT current_setting('server_version_num')::integer / 10000")" = 14
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0020_editor_entry
metrica_off(){ test "$(ro -d "$1" -c "SELECT count(*) FROM site_settings WHERE id=1 AND (NOT (values ? 'metrica_counter_id') OR values->'metrica_counter_id'='null'::jsonb)")" = 1; }
metrica_off "$DB" # Never clear or configure an existing counter automatically.
DBBYTES=$(ro -d "$DB" -c 'SELECT pg_database_size(current_database())')
PGDIR=$(ro -d postgres -c "SHOW data_directory")
STATIC=$(readlink -f "$OLD/backend/static");test -d "$STATIC"
STATICBYTES=$(du -sb "$STATIC" | awk 'END{print $1}'); OLDBYTES=$(du -sb "$O" | awk 'END{print $1}')
for n in "$DBBYTES" "$STATICBYTES" "$OLDBYTES";do [[ $n =~ ^[0-9]+$ ]];done
# Shared-device estimates are cumulative: source, immutable asset union, local
# DB/static backup and one serial restored scratch DB + WAL headroom.
python3 "$PAYLOAD/prepare.py" space \
 --require /home/projects/logos/releases "$((ASSETBYTES+268435456))" \
 --require /var/www/logos/releases "$((OLDBYTES+ASSETBYTES+134217728))" \
 --require /var/backups "$((2*DBBYTES+STATICBYTES+268435456))" \
 --require "$PGDIR" "$((3*DBBYTES+268435456))"
memory(){ local need=$1;awk -v need="$need" '/^MemTotal:/{total=$2} /^MemAvailable:/{available=$2} END{exit !(total>=1700000 && available>=need)}' /proc/meminfo; }
memory 262144
STAMP=$(date -u +%Y%m%dT%H%M%SZ);B=/var/backups/logos-l05-before-$STAMP
test ! -e "$B";install -d -m 0700 "$B" "$B/config"
nginx -t >"$B/nginx-preflight.log" 2>&1
cp -aL "$P" "$B/config/public.conf";cp -aL "$E" "$B/config/editor.conf"
cp -aL "$N" "$B/config/nginx-editor.conf";cp -aL "$NP" "$B/config/nginx-public.conf"
cp -aL /etc/logos-web.env /etc/logos-editor.env "$B/config/"
printf '%s\n' "$(readlink "$CUR")" > "$B/config/current.txt"
# Preserve exact current ingress/env; verify byte-for-byte before and after.
sha256sum "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env > "$B/config/unchanged.sha256"
install -d -m 0755 "$R" "$R/backend" "$R/frontend" "$U"
git -C "$G" archive "$BACKEND" | tar -x -C "$R/backend"
git -C "$F" archive "$FRONTEND" | tar -x -C "$R/frontend"
PUBPID=$(systemctl show -p MainPID --value "$PU"); EDPID=$(systemctl show -p MainPID --value "$EU")
[[ $PUBPID =~ ^[0-9]+$ && $EDPID =~ ^[0-9]+$ && $PUBPID -gt 1 && $EDPID -gt 1 ]]
USER=$(systemctl show -p User --value "$EU");[[ -n $USER && $USER != root && $(systemctl show -p User --value "$PU") = "$USER" ]]
python3 "$PAYLOAD/prepare.py" live --old "$OLD" --target "$R" --assets "$U" --old-assets "$O" --payload "$PAYLOAD" --backup "$B" --db "$DB" --role "$ROLE" --domain "$DOMAIN" --public-dropin "$P" --editor-dropin "$E" --public-pid "$PUBPID" --editor-pid "$EDPID" --pg-port "$PGPORT" --public-port "$PP" --editor-port "$EP" >"$B/staging.log" 2>&1
find "$R" "$U" -type d -exec chmod 0755 {} +;find "$R" "$U" -type f -exec chmod a+r {} +
test "$(readlink -f "$R/backend/static")" = "$STATIC"
test "$(readlink -f "$R/backend/.venv")" = "$(readlink -f "$OLD/backend/.venv")"
runuser -u "$USER" -- test -r "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/.venv/bin/python"
cli(){ python3 "$PAYLOAD/prepare.py" cli --backup "$B" --target "$R" --user "$USER" --db "$2" "$1" >>"$B/migration.log" 2>&1; }
cli check "$DB"
# Dynamic entry is already initialized. Version may be >1; never seed/recover/reset.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
# Never put the actual path in a curl process argument, stdout, manifest or Git.
curlp(){ local path=$1;shift;printf 'url = "%s"\n' "$BASE$path" | "${H[@]}" --config - "$@" 2>/dev/null; }
http(){ local want=$1 path=$2;shift 2;test "$(curlp "$path" "$@" -o /dev/null -w '%{http_code}')" = "$want"; }
http 200 /;http 200 "$ENTRY";http 200 /api/public/v1/sites/logos/bootstrap;http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
# Private data fingerprint: all hash rows stay inside a stream to aggregate
# SHA256, and no content, tokens, path or credentials are printed.
snapshot(){
 local db=$1 output=$2 table ordering
 : > "$output"
 for spec in 'publications id' 'publication_draft_revisions publication_id,version' 'publication_published_revisions publication_id,version' 'users uid' 'editor_grants user_uid' 'editor_sessions token_digest' 'categories id' 'editor_entry_settings id' 'site_settings id';do
  read -r table ordering <<<"$spec"
  printf '%s ' "$table" >> "$output"
  ro -d "$db" -c "SELECT encode(sha256(convert_to((to_jsonb(t)-'creation_request_hash')::text,'UTF8')),'hex') FROM $table AS t ORDER BY $ordering" | sha256sum | cut -d' ' -f1 >> "$output"
 done
 for table in media_assets publication_image_snapshots site_logo_snapshot pages page_blocks editorial_collections editorial_works;do
  printf '%s count ' "$table" >> "$output";ro -d "$db" -c "SELECT count(*) FROM $table" >> "$output"
 done
}
check_0021(){
 test "$(ro -d "$1" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
 test "$(ro -d "$1" -c 'SELECT count(*) FROM publications WHERE creation_request_hash IS NOT NULL')" = 0
 test "$(ro -d "$1" -c "SELECT count(*) FROM pg_constraint WHERE conname='ck_publication_creation_request_hash' AND conrelid='publications'::regclass AND convalidated")" = 1
 metrica_off "$1"
}
# Only local, unique rehearsal DB, never a second cluster or live restore.
SCRATCH="logos_l05_rehearsal_$(openssl rand -hex 8)"; [[ $SCRATCH =~ ^logos_l05_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]]
printf '%s\n' "$SCRATCH" > "$B/rehearsal-db"
created=0;phase=pre;stopped=0
drop_scratch(){
 if ((created));then
  [[ $SCRATCH =~ ^logos_l05_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]] || return 1
  test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$SCRATCH' AND backend_type='client backend'")" = 0 || return 1
  runuser -u postgres -- "$PG/dropdb" -w -h "$SOCK" -p "$PGPORT" "$SCRATCH" >>"$B/rehearsal.log" 2>&1 || return 1
  created=0
 fi
}
onexit(){
 local ec=$?;trap - EXIT
 if ((ec!=0));then
  drop_scratch || echo "LOGOS_L05_REHEARSAL_CLEANUP_REQUIRED backup=$B"
  if [[ $phase = pre && $stopped = 1 ]];then
   systemctl start "$PU" "$EU" || true
   echo "LOGOS_L05_STOPPED_BEFORE_LIVE_MIGRATION old_services_restart_attempted backup=$B"
  else
   echo "LOGOS_L05_STOPPED phase=$phase backup=$B; NO automated DB downgrade/restore. Preserve data; inspect private logs."
  fi
 fi
 exit "$ec"
}
trap onexit EXIT
stopped=1;systemctl stop "$EU" "$PU"
if systemctl is-active --quiet "$EU" || systemctl is-active --quiet "$PU";then exit 1;fi
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
memory 393216
# An administrator could have changed the path during staging. Capture the
# final authoritative value after both services stop, without resetting it.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
metrica_off "$DB"
# Final consistent protected backup while both services are stopped.
snapshot "$DB" "$B/live.before"
runuser -u postgres -- "$PG/pg_dump" -w -h "$SOCK" -p "$PGPORT" -Fc -d "$DB" > "$B/database.dump"
"$PG/pg_restore" --list "$B/database.dump" > "$B/database.list"
grep -q 'TABLE public publications' "$B/database.list"
tar -C "$STATIC" -cf "$B/static.tar" .
tar -tf "$B/static.tar" > "$B/static.list"
(cd "$B" && sha256sum database.dump static.tar > SHA256SUMS && sha256sum -c SHA256SUMS)
test "$(ro -d postgres -c "SELECT count(*) FROM pg_database WHERE datname='$SCRATCH'")" = 0
ENC=$(ro -d "$DB" -c "SHOW server_encoding"); COL=$(ro -d "$DB" -c "SHOW lc_collate"); CTYPE=$(ro -d "$DB" -c "SHOW lc_ctype")
runuser -u postgres -- "$PG/createdb" -w -h "$SOCK" -p "$PGPORT" --template=template0 --owner="$ROLE" --encoding="$ENC" --lc-collate="$COL" --lc-ctype="$CTYPE" "$SCRATCH" >>"$B/rehearsal.log" 2>&1
created=1
runuser -u postgres -- "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c "REVOKE CONNECT ON DATABASE \"$SCRATCH\" FROM PUBLIC; GRANT CONNECT ON DATABASE \"$SCRATCH\" TO \"$ROLE\";" >>"$B/rehearsal.log" 2>&1
# Root opens protected dump. Serial pg_restore reads stdin; no --create,
# no --clean, no live target, no changes to global PostgreSQL settings.
cat "$B/database.dump" | runuser -u postgres -- env PGOPTIONS='-c work_mem=2MB -c maintenance_work_mem=32MB -c max_parallel_workers_per_gather=0' "$PG/pg_restore" -w -h "$SOCK" -p "$PGPORT" --exit-on-error --single-transaction --dbname="$SCRATCH" >>"$B/rehearsal.log" 2>&1
test "$(ro -d "$SCRATCH" -c 'SELECT version_num FROM alembic_version')" = logos_0020_editor_entry
snapshot "$SCRATCH" "$B/rehearsal.before";cmp -s "$B/live.before" "$B/rehearsal.before"
cli migrate "$SCRATCH";check_0021 "$SCRATCH"
snapshot "$SCRATCH" "$B/rehearsal.after";cmp -s "$B/rehearsal.before" "$B/rehearsal.after"
drop_scratch
# The original live DB must still match its final backup just before forward DDL.
(cd "$B" && sha256sum -c SHA256SUMS)
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
snapshot "$DB" "$B/live.pre-ddl";cmp -s "$B/live.before" "$B/live.pre-ddl"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0020_editor_entry
memory 393216
phase=database
cli migrate "$DB";check_0021 "$DB"
snapshot "$DB" "$B/live.after";cmp -s "$B/live.before" "$B/live.after"
# Preserve the existing dynamic-only editor / public split and existing Nginx ingress.
phase=release
install -m 0644 "$B/public.next" "$P";install -m 0644 "$B/editor.next" "$E"
systemctl daemon-reload
for u in "$PU" "$EU";do test "$(systemctl show -p WorkingDirectory --value "$u")" = "$R/backend";done
ln -s "$U" "$CUR.next-$STAMP";mv -Tf "$CUR.next-$STAMP" "$CUR"
systemctl start "$PU" "$EU"
wait_ready(){ local ok=0;for i in $(seq 1 30);do if http 200 / && http 200 "$ENTRY";then ok=1;break;fi;sleep 1;done;test "$ok" = 1; }
wait_ready
for path in / /catalog /sitemap.xml /robots.txt /api/public/v1/sites/logos/bootstrap /api/public/v1/sites/logos/settings;do
 test "$(curlp "$path" -o "$B/public-check" -w '%{http_code}')" = 200
 if [[ $ENTRY != /editor ]];then
  python3 - "$B/entry" "$B/public-check" <<'PY'
import sys,pathlib
assert pathlib.Path(sys.argv[1]).read_text().strip().encode() not in pathlib.Path(sys.argv[2]).read_bytes()
PY
 fi
done
curlp /api/public/v1/sites/logos/settings --fail > "$B/settings.public"
python3 - "$B/settings.public" <<'PY'
import sys,json
assert json.load(open(sys.argv[1]))['settings'].get('metrica_counter_id') is None
PY
curlp / --fail > "$B/public.html"
curlp "$ENTRY" --fail -D "$B/editor.headers" > "$B/editor.html"
grep -qi no-store "$B/editor.headers";grep -qi noindex "$B/editor.headers"
# Validate actual served new entry assets and previous immutable entry assets.
python3 - "$PAYLOAD/prepare.py" "$PAYLOAD/manifest.json" "$B" "$OLD" "$U" <<'PY' > "$B/asset-urls"
import importlib.util,json,pathlib,sys
sp=importlib.util.spec_from_file_location('prep',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
report=json.load(open(sys.argv[2]));b=pathlib.Path(sys.argv[3]);old=pathlib.Path(sys.argv[4]);assets=pathlib.Path(sys.argv[5])
entry=(b/'entry').read_text().strip()
assert f'name="logos-editor-entry-path" content="{entry}"' in (b/'editor.html').read_text()
entries=set()
for mode in ('public','editor'):
 p=m.Entries();p.feed((b/(mode+'.html')).read_text());assert set(report['entries'][mode])<=p.assets
 entries.update(report['entries'][mode]);entries.update(m.entry_assets(old/('dist-'+mode)))
for raw in sorted(entries):
 p=m.regular(assets,m.safe_rel(raw,m.ASSET_PREFIXES));print('/'+raw,m.digest(p))
PY
while read -r path expected;do test "$(curlp "$path" --fail | sha256sum | cut -d' ' -f1)" = "$expected";done < "$B/asset-urls"
for suffix in /categories /settings /collections /drafts/5b82b7bf-0463-4f27-9c38-31cffc8dfcc0;do http 200 "$ENTRY$suffix";done
if [[ $ENTRY != /editor ]];then for path in /editor /editor/ /editor/settings;do http 404 "$path";done;fi
http 404 /not-a-logos-page-l05
http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin'
http 403 /api/editor/me -H 'Origin: https://invalid.example'
test "$(readlink -f "$CUR")" = "$U"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
# No comparison of session/article counts after startup: legitimate real usage may
# have resumed. Protected pre/post DDL fingerprints were checked before startup.
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
nginx -t > "$B/nginx-postflight.log" 2>&1
for u in "$PU" "$EU" nginx.service;do systemctl is-active --quiet "$u";done
# Credentials copied for migration are no longer needed; backup env remains root-only.
rm -f -- "$B/service-env.json"
trap - EXIT
printf 'LOGOS_L05_OK\nBACKEND=%s\nFRONTEND=%s\nDB=logos_0021_initial_draft\nBACKUP=%s\n' "$BACKEND" "$FRONTEND" "$B"
