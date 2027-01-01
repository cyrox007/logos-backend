#!/bin/bash
# L07 R03: preserve exact PG14 proof and wait bounded after final DB checks; floors unchanged.
set -Eeuo pipefail
umask 077
set +x
# All validation uses assertions; never permit inherited Python optimization.
export PYTHONOPTIMIZE=0
[[ ${LOGOS_L07_APPLY:-} = YES ]] || { echo 'LOGOS_L07_NOT_AUTHORIZED'; exit 2; }
PAYLOAD=$(cd "$(dirname "$0")" && pwd -P)
[[ -f $PAYLOAD/manifest.json && ! -L $PAYLOAD/manifest.json ]] || { echo 'LOGOS_L07_NOT_SEALED'; exit 2; }
G=$(readlink -f "${1:?backend git directory}"); DELIVERY=${2:?pinned verified delivery commit}
F=/home/projects/logos/frontend
OLD=/home/projects/logos/releases/l06-41821bc0-e07a5764
OLD_BACKEND=/home/projects/logos/releases/l05-41821bc0-072acbe8
O=/var/www/logos/releases/l06-41821bc0-e07a5764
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
BASE="https://$DOMAIN"; H=(curl -sS --max-time 15 --noproxy "$DOMAIN" --resolve "$DOMAIN:443:127.0.0.1")
# Data lines, never source/eval manifest. Require full hashes and exact current trees.
mapfile -t manifest < <(python3 "$PAYLOAD/prepare.py" info --payload "$PAYLOAD")
[[ ${#manifest[@]} = 10 ]]
BACKEND=${manifest[0]}; BTREE=${manifest[1]}; BCH=${manifest[2]}; BCI=${manifest[3]}
FRONTEND=${manifest[4]}; FTREE=${manifest[5]}; FCH=${manifest[6]}; FCI=${manifest[7]}; TAG=${manifest[8]}; ASSETBYTES=${manifest[9]}
unset manifest
for sha in "$BACKEND" "$BTREE" "$BCH" "$FRONTEND" "$FTREE" "$FCH"; do [[ $sha =~ ^[0-9a-f]{40}$ ]];done
[[ "$BCI" =~ ^[0-9]+$ && "$FCI" =~ ^[0-9]+$ && "$ASSETBYTES" =~ ^[0-9]+$ ]]
test "$TAG" = "l07-${BACKEND:0:8}-${FRONTEND:0:8}"
# First L07 staging was never activated. Preserve it byte-for-byte; new retry
# uses a fresh dedicated suffix, with all normal old-runtime and DB guards.
R=/home/projects/logos/releases/$TAG-r03; U=/var/www/logos/releases/$TAG-r03
exec 9>/run/lock/logos-l07-deploy.lock; flock -n 9
test ! -e "$R"; test ! -e "$U"
test -d "$OLD_BACKEND/backend"; test -d "$O"; test -L "$CUR"; test "$(readlink -f "$CUR")" = "$O"
# The delivery is the Git-pinned child of the reviewed source commit. Working
# checkouts are not modified; exact archives only.
test "$(git -C "$G" rev-parse "$DELIVERY^1")" = "$BACKEND"
test "$(git -C "$G" rev-list --parents -n1 "$DELIVERY" | wc -w)" = 2
git -C "$G" diff --name-only "$BACKEND" "$DELIVERY" | awk 'BEGIN{n=0} {if($0 !~ /^delivery\/l07\//)exit 1;n++} END{if(!n)exit 1}'
for f in deploy.sh prepare.py manifest.json;do
 git -C "$G" show "$DELIVERY:delivery/l07/$f" | cmp -s - "$PAYLOAD/$f"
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
# Existing L05 runtime backend remained unchanged in L06; check each tracked byte.
python3 - "$G" "$OLD_BACKEND/backend" <<'PYBASE'
import hashlib,pathlib,subprocess,sys
repo,root=sys.argv[1:];root=pathlib.Path(root)
entries=subprocess.check_output(['git','-C',repo,'ls-tree','-r','-z','41821bc09a93c39387004df5ec50fce8c53909ea']).split(b'\0')
n=0
for raw in entries:
 if not raw: continue
 meta,name=raw.split(b'\t',1);mode,kind,sha=meta.decode().split()
 assert kind=='blob' and mode in ('100644','100755')
 path=root/name.decode()
 assert path.is_file() and not path.is_symlink()
 data=path.read_bytes()
 assert hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()==sha
 n+=1
assert n==103
print('Existing backend 103 tracked bytes verified')
PYBASE
for u in "$PU" "$EU";do systemctl is-active --quiet "$u";test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD_BACKEND/backend";done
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
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
systemctl is-active --quiet logos-pg-backup.timer
# Preserve actual existing settings in pre/post fingerprint, never set a counter.
DBBYTES=$(ro -d "$DB" -c 'SELECT pg_database_size(current_database())')
PGDIR=$(ro -d postgres -c "SHOW data_directory")
STATIC=$(readlink -f "$OLD_BACKEND/backend/static");test -d "$STATIC"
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
# Never lower the original resource floor. A completed serial restore can
# temporarily depress MemAvailable; allow reclamation with a bounded wait.
wait_memory(){
 local need=$1 stage=$2 i available
 for i in $(seq 0 24);do
  available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
  if memory "$need";then
   printf 'Memory gate %s OK: %s KiB available (required %s)\n' "$stage" "$available" "$need"
   return 0
  fi
  if ((i==0 || i==24));then printf 'Memory gate %s: %s KiB available (required %s)\n' "$stage" "$available" "$need";fi
  if ((i<24));then sleep 5;fi
 done
 echo "Memory gate $stage timed out; no live migration"
 return 1
}
wait_memory 262144 staging
STAMP=$(date -u +%Y%m%dT%H%M%SZ);B=/var/backups/logos-l07-before-$STAMP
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
python3 "$PAYLOAD/prepare.py" live --old "$OLD" --old-backend "$OLD_BACKEND" --target "$R" --assets "$U" --old-assets "$O" --payload "$PAYLOAD" --backup "$B" --db "$DB" --role "$ROLE" --domain "$DOMAIN" --public-dropin "$P" --editor-dropin "$E" --public-pid "$PUBPID" --editor-pid "$EDPID" --pg-port "$PGPORT" --public-port "$PP" --editor-port "$EP" >"$B/staging.log" 2>&1
find "$R" "$U" -type d -exec chmod 0755 {} +;find "$R" "$U" -type f -exec chmod a+r {} +
test "$(readlink -f "$R/backend/static")" = "$STATIC"
test "$(readlink -f "$R/backend/.venv")" = "$(readlink -f "$OLD_BACKEND/backend/.venv")"
runuser -u "$USER" -- test -r "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/.venv/bin/python"
cli(){ python3 "$PAYLOAD/prepare.py" cli --backup "$B" --target "$R" --user "$USER" --db "$2" "$1" >>"$B/migration.log" 2>&1; }
cli check "$DB"
# Dynamic entry is already initialized. Version may be >1; never seed/recover/reset.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
# Never put the actual path in a curl process argument, stdout, manifest or Git.
curlp(){ local path=$1;shift;printf 'url = "%s"\n' "$BASE$path" | "${H[@]}" --config - "$@" 2>/dev/null; }
http(){ local want=$1 path=$2;shift 2;test "$(curlp "$path" "$@" -o /dev/null -w '%{http_code}')" = "$want"; }
http 200 /;http 200 /catalog/massovaya-kultura/kamennoe-serdtse;http 200 "$ENTRY";http 200 /api/public/v1/sites/logos/bootstrap;http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
# Private data fingerprint: all hash rows stay inside a stream to aggregate
# SHA256, and no content, tokens, path or credentials are printed.
snapshot(){
 local db=$1 output=$2 table ordering
 : > "$output"
 for spec in 'publications id' 'publication_draft_revisions publication_id,version' 'publication_published_revisions publication_id,version' 'users uid' 'editor_grants user_uid' 'editor_sessions token_digest' 'categories id' 'editor_entry_settings id' 'site_settings id';do
  read -r table ordering <<<"$spec"
  printf '%s ' "$table" >> "$output"
  ro -d "$db" -c "SELECT encode(sha256(convert_to((to_jsonb(t))::text,'UTF8')),'hex') FROM $table AS t ORDER BY $ordering" | sha256sum | cut -d' ' -f1 >> "$output"
 done
 for table in media_assets publication_image_snapshots site_logo_snapshot pages page_blocks editorial_collections editorial_works;do
  printf '%s ' "$table" >> "$output";ro -d "$db" -c "SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM $table AS t ORDER BY to_jsonb(t)::text" | sha256sum | cut -d' ' -f1 >> "$output"
 done
}
check_0022(){
 test "$(ro -d "$1" -c 'SELECT version_num FROM alembic_version')" = logos_0022_article_import
 for table in editor_article_imports editor_article_import_images editor_article_import_cancellations; do
  test "$(ro -d "$1" -c "SELECT count(*) FROM $table")" = 0
 done
 test "$(ro -d "$1" -c "SELECT count(*) FROM pg_constraint WHERE conname IN ('ck_article_import_state','ck_article_import_image') AND convalidated")" = 2
 test "$(ro -d "$1" -c "SELECT count(*) FROM pg_indexes WHERE schemaname='public' AND indexname IN ('ix_article_import_cancellation_expiry','ix_article_import_owner','ix_article_import_expiry')")" = 3
}
# Only local, unique rehearsal DB, never a second cluster or live restore.
SCRATCH="logos_l07_rehearsal_$(openssl rand -hex 8)"; [[ $SCRATCH =~ ^logos_l07_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]]
printf '%s\n' "$SCRATCH" > "$B/rehearsal-db"
created=0;phase=pre;stopped=0
drop_scratch(){
 if ((created));then
  [[ $SCRATCH =~ ^logos_l07_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]] || return 1
  test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$SCRATCH' AND backend_type='client backend'")" = 0 || return 1
  runuser -u postgres -- "$PG/dropdb" -w -h "$SOCK" -p "$PGPORT" "$SCRATCH" >>"$B/rehearsal.log" 2>&1 || return 1
  created=0
 fi
}
onexit(){
 local ec=$?;trap - EXIT
 if ((ec!=0));then
  drop_scratch || echo "LOGOS_L07_REHEARSAL_CLEANUP_REQUIRED backup=$B"
  rm -f -- "$B/service-env.json"
  if [[ $phase = pre && $stopped = 1 ]];then
   if systemctl start "$PU" "$EU" && systemctl is-active --quiet "$PU" && systemctl is-active --quiet "$EU"; then
    echo "LOGOS_L07_STOPPED_BEFORE_LIVE_MIGRATION old_services_active backup=$B"
   else
    echo "LOGOS_L07_STOPPED_BEFORE_LIVE_MIGRATION old_services_restart_requires_check backup=$B"
   fi
  else
   echo "LOGOS_L07_STOPPED phase=$phase backup=$B; NO automated DB downgrade/restore. Preserve data; inspect private logs."
  fi
 fi
 exit "$ec"
}
trap onexit EXIT
stopped=1;systemctl stop "$EU" "$PU"
if systemctl is-active --quiet "$EU" || systemctl is-active --quiet "$PU";then exit 1;fi
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
wait_memory 393216 pre_backup
# An administrator could have changed the path during staging. Capture the
# final authoritative value after both services stop, without resetting it.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
# Final consistent protected backup while both services are stopped.
snapshot "$DB" "$B/live.before"
runuser -u postgres -- "$PG/pg_dump" -w -h "$SOCK" -p "$PGPORT" -Fc -d "$DB" > "$B/database.dump"
"$PG/pg_restore" --list "$B/database.dump" > "$B/database.list"
grep -q 'TABLE public publications' "$B/database.list"
tar -C "$STATIC" -cf "$B/static.tar" .
tar -tf "$B/static.tar" > "$B/static.list"
tar -C "$STATIC" -df "$B/static.tar" > "$B/static-compare.log" 2>&1
(cd "$B" && sha256sum database.dump static.tar > SHA256SUMS && sha256sum -c SHA256SUMS)
# Reuse only the previous verified PG14 rehearsal if the fresh complete
# logical dump (schema + data), static archive, old snapshot and all prior
# protected evidence are identical. Any failure takes the original fresh
# restore branch. Never reuse an earlier backup as today's rollback backup.
PRIOR=/var/backups/logos-l07-before-20270101T185429Z
PRIOR_RELEASE=/home/projects/logos/releases/l07-ac1de0b7-d99aaae0
prior_proof(){
 local f prior_scratch actual
 [[ -d $PRIOR && ! -L $PRIOR && $(stat -c %u "$PRIOR") = 0 && $(stat -c %a "$PRIOR") = 700 ]] || return 1
 for f in SHA256SUMS database.dump static.tar live.before rehearsal.before rehearsal.after live.pre-ddl migration.log rehearsal.log rehearsal-db entry config/public.conf config/editor.conf config/current.txt config/unchanged.sha256;do
  [[ -f $PRIOR/$f && ! -L $PRIOR/$f && $(stat -c %u "$PRIOR/$f") = 0 ]] || return 1
  local m; m=$(stat -c %a "$PRIOR/$f") || return 1
  if [[ $f != config/* ]]; then (( (8#$m & 077) == 0 )) || return 1; fi
 done
 [[ -d $PRIOR/config && ! -L $PRIOR/config && $(stat -c %u "$PRIOR/config") = 0 && $(stat -c %a "$PRIOR/config") = 700 ]] || return 1
 test ! -e "$PRIOR/live.after" || return 1
 # Strict two-file checksum manifest; do not follow arbitrary stored paths.
 awk 'NF!=2 || length($1)!=64 || $1 !~ /^[0-9a-f]+$/ || ($2!="database.dump" && $2!="static.tar"){bad=1} {n++;seen[$2]++} END{exit bad || n!=2 || seen["database.dump"]!=1 || seen["static.tar"]!=1}' "$PRIOR/SHA256SUMS" || return 1
 (cd "$PRIOR" && sha256sum -c SHA256SUMS) >>"$B/rehearsal-reuse.log" 2>&1 || return 1
 for f in rehearsal.before rehearsal.after live.pre-ddl;do cmp -s "$PRIOR/live.before" "$PRIOR/$f" || return 1;done
 cmp -s "$PRIOR/live.before" "$B/live.before" || return 1
 cmp -s "$PRIOR/entry" "$B/entry" || return 1
 cmp -s "$PRIOR/config/public.conf" "$P" || return 1
 cmp -s "$PRIOR/config/editor.conf" "$E" || return 1
 cmp -s "$PRIOR/config/current.txt" "$B/config/current.txt" || return 1
 cmp -s "$PRIOR/config/unchanged.sha256" "$B/config/unchanged.sha256" || return 1
 test "$(grep -c 'Running upgrade logos_0021_initial_draft -> logos_0022_article_import' "$PRIOR/migration.log")" = 1 || return 1
 if grep -Eiq '(^|[^[:alpha:]])(ERROR|FATAL|Traceback|FAILED)([^[:alpha:]]|$)' "$PRIOR/migration.log" "$PRIOR/rehearsal.log";then return 1;fi
 prior_scratch=$(cat "$PRIOR/rehearsal-db") || return 1
 [[ $prior_scratch =~ ^logos_l07_rehearsal_[0-9a-f]{16}$ && $prior_scratch != "$DB" && $prior_scratch != "$SCRATCH" ]] || return 1
 test "$(ro -d postgres -c "SELECT count(*) FROM pg_database WHERE datname='$prior_scratch'")" = 0 || return 1
 # Confirm previous rehearsal ran exact accepted backend bytes; the abandoned
 # staging is read-only here, not reused as a runtime directory.
 python3 - "$G" "$BACKEND" "$PRIOR_RELEASE/backend" <<'PYREUSE' || return 1
import hashlib,pathlib,subprocess,sys
repo,head,root=sys.argv[1:];root=pathlib.Path(root)
assert root.is_dir() and not root.is_symlink()
for raw in subprocess.check_output(['git','-C',repo,'ls-tree','-r','-z',head]).split(b'\0'):
 if not raw: continue
 meta,name=raw.split(b'\t',1);mode,kind,sha=meta.decode().split()
 assert kind=='blob' and mode in ('100644','100755')
 path=root/name.decode();assert path.is_file() and not path.is_symlink()
 data=path.read_bytes();assert hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()==sha
PYREUSE
 # Full logical content, not just selected snapshots: stream all schema/data
 # through SHA256. A changed sequence, row, schema, policy or nondeterministic
 # pg_restore representation simply disables reuse. No SQL or secrets printed.
 local mode old_hash new_hash
 local -a hash_options=()
 # If installed pg_restore advertises its restriction-key switch, pin a
 # deterministic alphanumeric key. This affects only emitted control syntax;
 # SQL is hashed, never executed. Otherwise compare every emitted byte as-is.
 if "$PG/pg_restore" --help | grep -- '--restrict-key' >/dev/null;then
  hash_options=(--restrict-key=LogosL07R02HashOnly20270101)
 fi
 for mode in schema-only data-only;do
  old_hash=$("$PG/pg_restore" "${hash_options[@]}" --"$mode" --file=- "$PRIOR/database.dump" 2>>"$B/rehearsal-reuse.log" | sha256sum | cut -d' ' -f1) || return 1
  new_hash=$("$PG/pg_restore" "${hash_options[@]}" --"$mode" --file=- "$B/database.dump" 2>>"$B/rehearsal-reuse.log" | sha256sum | cut -d' ' -f1) || return 1
  [[ $old_hash =~ ^[0-9a-f]{64}$ && $old_hash = "$new_hash" ]] || return 1
 done
 cmp -s "$PRIOR/static.tar" "$B/static.tar" || return 1
 tar -C "$STATIC" -df "$PRIOR/static.tar" >>"$B/rehearsal-reuse.log" 2>&1 || return 1
 printf '%s\n' 'Prior full logical DB and static archive equal fresh backup; prior PG14 migration rehearsal proved' >> "$B/rehearsal-reuse.log" || return 1
}
if prior_proof;then
 echo "L07 earlier exact PG14 rehearsal revalidated against fresh complete backup; no duplicate restore"
else
 echo "L07 prior rehearsal not fully equivalent; fresh isolated restore required"
test "$(ro -d postgres -c "SELECT count(*) FROM pg_database WHERE datname='$SCRATCH'")" = 0
ENC=$(ro -d "$DB" -c "SHOW server_encoding"); COL=$(ro -d "$DB" -c "SHOW lc_collate"); CTYPE=$(ro -d "$DB" -c "SHOW lc_ctype")
runuser -u postgres -- "$PG/createdb" -w -h "$SOCK" -p "$PGPORT" --template=template0 --owner="$ROLE" --encoding="$ENC" --lc-collate="$COL" --lc-ctype="$CTYPE" "$SCRATCH" >>"$B/rehearsal.log" 2>&1
created=1
runuser -u postgres -- "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c "REVOKE CONNECT ON DATABASE \"$SCRATCH\" FROM PUBLIC; GRANT CONNECT ON DATABASE \"$SCRATCH\" TO \"$ROLE\";" >>"$B/rehearsal.log" 2>&1
# Root opens protected dump. Serial pg_restore reads stdin; no --create,
# no --clean, no live target, no changes to global PostgreSQL settings.
cat "$B/database.dump" | runuser -u postgres -- env PGOPTIONS='-c work_mem=2MB -c maintenance_work_mem=32MB -c max_parallel_workers_per_gather=0' "$PG/pg_restore" -w -h "$SOCK" -p "$PGPORT" --exit-on-error --single-transaction --dbname="$SCRATCH" >>"$B/rehearsal.log" 2>&1
test "$(ro -d "$SCRATCH" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
snapshot "$SCRATCH" "$B/rehearsal.before";cmp -s "$B/live.before" "$B/rehearsal.before"
cli migrate "$SCRATCH";check_0022 "$SCRATCH"
snapshot "$SCRATCH" "$B/rehearsal.after";cmp -s "$B/rehearsal.before" "$B/rehearsal.after"
drop_scratch
fi
wait_memory 393216 post_rehearsal
# The original live DB must still match its final backup just before forward DDL.
(cd "$B" && sha256sum -c SHA256SUMS)
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
snapshot "$DB" "$B/live.pre-ddl";cmp -s "$B/live.before" "$B/live.pre-ddl"
# Final heavy work is complete. A read-only lightweight guard captures the
# revision, other DB clients and write counters. While Logos stays stopped,
# wait up to 120s for the ORIGINAL floor AFTER these final checks. Recheck
# only the lightweight guard, then memory immediately, with no heavy work
# between successful memory gate and live DDL. Unexpected writes/clients
# or revision change must fail closed rather than continue.
final_db_guard(){
 ro -d "$DB" -c "SELECT version_num || '|' || (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()) || '|' || tup_inserted || '|' || tup_updated || '|' || tup_deleted || '|' || COALESCE(stats_reset::text,'none') FROM alembic_version CROSS JOIN pg_stat_database WHERE datname=current_database()"
}
FINAL_DB=$(final_db_guard)
[[ $FINAL_DB =~ ^logos_0021_initial_draft\|0\|[0-9]+\|[0-9]+\|[0-9]+\|[^[:cntrl:]]+$ ]] || { echo "Final DB guard: revision or concurrent client changed; no migration"; exit 1; }
wait_final_gate(){
 local i observed available
 for i in $(seq 0 24);do
  if memory 393216;then
   observed=$(final_db_guard) || { echo "Final DB guard failed; no migration"; return 1; }
   if [[ $observed != "$FINAL_DB" ]];then
    echo "Final DB guard: revision, clients or write counters changed; no migration"
    return 1
   fi
   if memory 393216;then
    echo "Memory gate final_ddl OK: original 393216 KiB floor, DB unchanged"
    return 0
   fi
  fi
  if ((i==0 || i==24));then
   available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
   printf 'Memory gate final_ddl: %s KiB available (required 393216)\n' "$available"
  fi
  if ((i<24));then sleep 5;fi
 done
 echo "Memory gate final_ddl timed out; no live migration"
 return 1
}
wait_final_gate
phase=database
cli migrate "$DB";check_0022 "$DB"
snapshot "$DB" "$B/live.after";cmp -s "$B/live.before" "$B/live.after"
tar -C "$STATIC" -df "$B/static.tar" > "$B/static-postflight.log" 2>&1
# Preserve the existing dynamic-only editor / public split and existing Nginx ingress.
phase=release
install -m 0644 "$B/public.next" "$P";install -m 0644 "$B/editor.next" "$E"
systemctl daemon-reload
for u in "$PU" "$EU";do test "$(systemctl show -p WorkingDirectory --value "$u")" = "$R/backend";done
ln -s "$U" "$CUR.next-$STAMP";mv -Tf "$CUR.next-$STAMP" "$CUR"
systemctl start "$PU" "$EU"
wait_ready(){ local ok=0;for i in $(seq 1 30);do if http 200 / && http 200 "$ENTRY";then ok=1;break;fi;sleep 1;done;test "$ok" = 1; }
wait_ready
for path in / /catalog /catalog/massovaya-kultura/kamennoe-serdtse /sitemap.xml /robots.txt /api/public/v1/sites/logos/bootstrap /api/public/v1/sites/logos/settings;do
 test "$(curlp "$path" -o "$B/public-check" -w '%{http_code}')" = 200
 if [[ $ENTRY != /editor ]];then
  python3 - "$B/entry" "$B/public-check" <<'PY'
import sys,pathlib
assert pathlib.Path(sys.argv[1]).read_text().strip().encode() not in pathlib.Path(sys.argv[2]).read_bytes()
PY
 fi
done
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
http 404 /not-a-logos-page-l07
http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/article-imports/current -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin'
http 403 /api/editor/me -H 'Origin: https://invalid.example'
test "$(readlink -f "$CUR")" = "$U"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0022_article_import
# No comparison of session/article counts after startup: legitimate real usage may
# have resumed. Protected pre/post DDL fingerprints were checked before startup.
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
nginx -t > "$B/nginx-postflight.log" 2>&1
test "$(readlink -f "$R/backend/static")" = "$STATIC"
systemctl is-active --quiet logos-pg-backup.timer
for u in "$PU" "$EU" nginx.service;do systemctl is-active --quiet "$u";done
# Credentials copied for migration are no longer needed; backup env remains root-only.
rm -f -- "$B/service-env.json"
trap - EXIT
printf 'LOGOS_L07_OK\nBACKEND=%s\nFRONTEND=%s\nDB=logos_0022_article_import\nBACKUP=%s\nRELEASE=%s-r03\n' "$BACKEND" "$FRONTEND" "$B" "$TAG"
