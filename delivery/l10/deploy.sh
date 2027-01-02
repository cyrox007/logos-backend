#!/bin/bash
# L10: pinned M03–M09 + AI09 release; fresh backup and additive PG14 migration rehearsal; prior RAM guards unchanged.
set -Eeuo pipefail
umask 077
set +x
# All validation uses assertions; never permit inherited Python optimization.
export PYTHONOPTIMIZE=0
[[ ${LOGOS_L10_APPLY:-} = YES ]] || { echo 'LOGOS_L10_NOT_AUTHORIZED'; exit 2; }
PAYLOAD=$(cd "$(dirname "$0")" && pwd -P)
[[ -f $PAYLOAD/manifest.json && ! -L $PAYLOAD/manifest.json ]] || { echo 'LOGOS_L10_NOT_SEALED'; exit 2; }
G=$(readlink -f "${1:?backend git directory}"); DELIVERY=${2:?pinned verified delivery commit}
# runuser/postgres need an accessible cwd; all release paths are already absolute.
cd /tmp
F=/home/projects/logos/frontend
OLD=/home/projects/logos/releases/l09-4314d945-51d78cc0-r02
OLD_BACKEND="$OLD"
O=/var/www/logos/releases/l09-4314d945-51d78cc0-r02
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
[[ ${#manifest[@]} = 8 ]]
BACKEND=${manifest[0]}; BTREE=${manifest[1]}
FRONTEND=${manifest[2]}; FTREE=${manifest[3]}; FCH=${manifest[4]}; FCI=${manifest[5]}
TAG=${manifest[6]}; ASSETBYTES=${manifest[7]}
unset manifest
for sha in "$BACKEND" "$BTREE" "$FRONTEND" "$FTREE" "$FCH"; do [[ $sha =~ ^[0-9a-f]{40}$ ]];done
[[ "$FCI" =~ ^[0-9]+$ && "$ASSETBYTES" =~ ^[0-9]+$ ]]
test "$TAG" = "l10-${BACKEND:0:8}-${FRONTEND:0:8}"
BASE_BACKEND=4314d945ab919f3e1e957aa04ea12af2a0d0f32c
BASE_FRONTEND=51d78cc088d1d3c3ca180ab670ea316561f4e77c
NEW_REVISION=logos_0029_note_transfer
# New dedicated release; never reuse an old staging or live directory.
R=/home/projects/logos/releases/$TAG; U=/var/www/logos/releases/$TAG
exec 9>/run/lock/logos-deploy.lock; flock -n 9
# Also serialize against the prior delivery lock while L09 is the old runtime.
exec 10>/run/lock/logos-l09-deploy.lock; flock -n 10
test ! -e "$R"; test ! -e "$U"
test -d "$OLD_BACKEND/backend"; test -d "$O"; test -L "$CUR"; test "$(readlink -f "$CUR")" = "$O"
# The delivery is the Git-pinned child of the reviewed source commit. Working
# checkouts are not modified; exact archives only.
test "$(git -C "$G" rev-parse "$DELIVERY^1")" = "$BACKEND"
test "$(git -C "$G" rev-list --parents -n1 "$DELIVERY" | wc -w)" = 2
git -C "$G" diff --name-only "$BACKEND" "$DELIVERY" | awk 'BEGIN{n=0} {if($0 !~ /^delivery\/l10\//)exit 1;n++} END{if(!n)exit 1}'
for f in deploy.sh prepare.py manifest.json pins.json checks.sh schema-delta.jsonl new-tables.txt migration-files.txt;do
 git -C "$G" show "$DELIVERY:delivery/l10/$f" | cmp -s - "$PAYLOAD/$f"
done
# Every backend merge since the installed release must be an exact reviewed
# sequential two-parent merge, tree identical to the accepted current head.
git -C "$G" fetch --no-tags origin refs/heads/main
git -C "$G" merge-base --is-ancestor "$BACKEND" FETCH_HEAD
test "$(git -C "$G" rev-parse "$BACKEND^{tree}")" = "$BTREE"
ci(){ curl -fsS --max-time 20 "https://api.github.com/repos/$1/actions/runs/$2" | python3 -c 'import json,sys;r=json.load(sys.stdin);assert r["status"]=="completed" and r["conclusion"]=="success" and r["head_sha"]==sys.argv[1]' "$3"; }
python3 - "$PAYLOAD/pins.json" <<'PYCHAIN' > "$PAYLOAD/chain.private"
import json,sys
m=json.load(open(sys.argv[1]))
for row in m['backend_chain']:
 print(row['pr'],row['merge'],row['head'],row['run'])
PYCHAIN
previous=$BASE_BACKEND
while read -r pr merge reviewed run;do
 [[ $pr =~ ^[0-9]+$ && $run =~ ^[0-9]+$ && $merge =~ ^[0-9a-f]{40}$ && $reviewed =~ ^[0-9a-f]{40}$ ]]
 test "$(git -C "$G" rev-list --parents -n1 "$merge")" = "$merge $previous $reviewed"
 test "$(git -C "$G" rev-parse "$merge^{tree}")" = "$(git -C "$G" rev-parse "$reviewed^{tree}")"
 ci cyrox007/logos-backend "$run" "$reviewed"
 previous=$merge
done < "$PAYLOAD/chain.private"
test "$previous" = "$BACKEND"
rm -f -- "$PAYLOAD/chain.private"
git -C "$F" fetch --no-tags origin refs/heads/master
git -C "$F" merge-base --is-ancestor "$FRONTEND" FETCH_HEAD
git -C "$F" merge-base --is-ancestor "$BASE_FRONTEND" "$FRONTEND"
test "$FCH" = "$FRONTEND"
test "$(git -C "$F" rev-parse "$FRONTEND^{tree}")" = "$FTREE"
python3 - "$PAYLOAD/pins.json" <<'PYFRONTCHAIN' > "$PAYLOAD/front-chain.private"
import json,sys
for row in json.load(open(sys.argv[1]))['frontend_chain']:
 print(row['pr'],row['merge'],row['head'])
PYFRONTCHAIN
previous=$BASE_FRONTEND
while read -r pr merge reviewed;do
 [[ $pr =~ ^[0-9]+$ && $merge =~ ^[0-9a-f]{40}$ && $reviewed =~ ^[0-9a-f]{40}$ ]]
 test "$(git -C "$F" rev-list --parents -n1 "$merge")" = "$merge $previous $reviewed"
 test "$(git -C "$F" rev-parse "$merge^{tree}")" = "$(git -C "$F" rev-parse "$reviewed^{tree}")"
 previous=$merge
done < "$PAYLOAD/front-chain.private"
test "$previous" = "$FRONTEND"
rm -f -- "$PAYLOAD/front-chain.private"
ci cyrox007/logos-frontend "$FCI" "$FCH"
source "$PAYLOAD/checks.sh"
for f in "$P" "$E" "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env; do test -f "$f";done
# Check every tracked byte of the exact L09 backend currently installed.
python3 - "$G" "$OLD_BACKEND/backend" <<'PYBASE'
import hashlib,pathlib,subprocess,sys
repo,root=sys.argv[1:];root=pathlib.Path(root)
entries=subprocess.check_output(['git','-C',repo,'ls-tree','-r','-z','4314d945ab919f3e1e957aa04ea12af2a0d0f32c']).split(b'\0')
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
assert n==113
print('Existing backend 113 tracked bytes verified')
PYBASE
for u in "$PU" "$EU";do systemctl is-active --quiet "$u";test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD_BACKEND/backend";done
# No Nginx transformation. Require the exact existing dynamic public-first gate.
grep -Fq '@logos_editor_candidate' "$N"
grep -Fq 'error_page 404 = @logos_editor_candidate;' "$N"
grep -Fq "proxy_pass http://127.0.0.1:$PP;" "$N"
grep -Fq "proxy_pass http://127.0.0.1:$EP;" "$N"
# Preserve the operator's existing distinct import body limits. Validate
# the actual location blocks without printing their content or editing Nginx.
python3 - "$N" <<'PYINGRESS'
import pathlib,re,sys
s=re.sub(r'#[^\n]*','',pathlib.Path(sys.argv[1]).read_text())
for route,limit in ((r'location\s*=\s*/api/editor/article-imports\s*\{','1600k'),
                    (r'location\s+(?:\^~\s+)?/api/editor/article-imports/\s*\{','4m')):
 matches=list(re.finditer(route,s));assert len(matches)==1
 start=matches[0].end();depth=1;end=start
 while depth and end<len(s):
  if s[end]=='{':depth+=1
  if s[end]=='}':depth-=1
  end+=1
 assert depth==0
 body=s[start:end-1]
 assert re.findall(r'\bclient_max_body_size\s+([^;\s]+)\s*;',body)==[limit]
 assert re.search(r'\bproxy_pass\s+http://127\.0\.0\.1:18743(?:/[^;]*)?\s*;',body)
print('Existing article import ingress limits verified (1600k / 4m)')
PYINGRESS

for x in pg_dump pg_restore psql createdb dropdb;do "$PG/$x" --version | grep -q ' 14\.';done
ro(){ runuser -u postgres -- env PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=300000 -c work_mem=2MB -c max_parallel_workers_per_gather=0 -c timezone=UTC -c search_path=pg_catalog,public' "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -At "$@"; }
ROLE=$(ro -d "$DB" -c 'SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()')
[[ $ROLE =~ ^[A-Za-z0-9_]+$ ]];test "$(ro -d "$DB" -c "SELECT current_setting('listen_addresses')")" = localhost
test "$(ro -d postgres -c "SELECT count(*) FROM pg_roles WHERE rolname='$ROLE' AND NOT rolsuper AND NOT rolcreaterole AND NOT rolcreatedb")" = 1
test "$(ro -d "$DB" -c "SELECT current_setting('server_version_num')::integer / 10000")" = 14
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0023_research_registry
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
 local need=$1 stage=$2 i available attempts=24
 if [[ $stage = post_rehearsal ]];then attempts=120;fi
 for i in $(seq 0 "$attempts");do
  available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
  if memory "$need";then
   printf 'Memory gate %s OK: %s KiB available (required %s)\n' "$stage" "$available" "$need"
   return 0
  fi
  if ((i==0 || i==attempts));then printf 'Memory gate %s: %s KiB available (required %s)\n' "$stage" "$available" "$need";fi
  if ((i<attempts));then sleep 5;fi
 done
 echo "Memory gate $stage timed out; no live migration"
 return 1
}
# Only lightweight metadata is read/copied before the scoped service stop.
# PSS is a conservative planning signal, never a substitute for the actual
# MemAvailable floors. Refuse even a scoped stop if the estimated recovery
# cannot reach the original 393216 KiB pre-backup requirement.
service_pss(){
 local unit=$1 pid=$2 cg pss
 [[ $unit = "$PU" || $unit = "$EU" ]] || return 1
 [[ $pid =~ ^[0-9]+$ && $pid -gt 1 ]] || return 1
 test "$(systemctl show -p MainPID --value "$unit")" = "$pid" || return 1
 cg=$(systemctl show -p ControlGroup --value "$unit") || return 1
 [[ $cg = "/system.slice/$unit" ]] || return 1
 awk -F: -v cg="$cg" '$NF==cg{found=1} END{exit !found}' "/proc/$pid/cgroup" || return 1
 pss=$(awk '/^Pss:/{print $2}' "/proc/$pid/smaps_rollup") || return 1
 [[ $pss =~ ^[0-9]+$ && $pss -gt 0 ]] || return 1
 test "$(systemctl show -p MainPID --value "$unit")" = "$pid" || return 1
 printf '%s\n' "$pss"
}
estimate_reclaim(){
 local p e available
 p=$(service_pss "$PU" "$PUBPID") || { echo "Logos public PID/cgroup/PSS check failed; no stop"; return 1; }
 e=$(service_pss "$EU" "$EDPID") || { echo "Logos editor PID/cgroup/PSS check failed; no stop"; return 1; }
 available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo) || return 1
 [[ $available =~ ^[0-9]+$ ]] || return 1
 printf 'Logos-only planning: current %s KiB, public PID %s PSS %s KiB, editor PID %s PSS %s KiB\n' "$available" "$PUBPID" "$p" "$EDPID" "$e"
 if ((available+p+e<393216));then
  echo 'Projected Logos-only RAM is insufficient for the original floor; no services stopped'
  return 1
 fi
}
PUBPID=$(systemctl show -p MainPID --value "$PU"); EDPID=$(systemctl show -p MainPID --value "$EU")
[[ $PUBPID =~ ^[0-9]+$ && $EDPID =~ ^[0-9]+$ && $PUBPID -gt 1 && $EDPID -gt 1 && $PUBPID -ne $EDPID ]]
estimate_reclaim
STAMP=$(date -u +%Y%m%dT%H%M%SZ);B=/var/backups/logos-l10-before-$STAMP
test ! -e "$B";install -d -m 0700 "$B" "$B/config"
nginx -t >"$B/nginx-preflight.log" 2>&1
cp -aL "$P" "$B/config/public.conf";cp -aL "$E" "$B/config/editor.conf"
cp -aL "$N" "$B/config/nginx-editor.conf";cp -aL "$NP" "$B/config/nginx-public.conf"
cp -aL /etc/logos-web.env /etc/logos-editor.env "$B/config/"
printf '%s\n' "$(readlink "$CUR")" > "$B/config/current.txt"
# Preserve exact current ingress/env; verify byte-for-byte before and after.
sha256sum "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env > "$B/config/unchanged.sha256"
USER=$(systemctl show -p User --value "$EU");[[ -n $USER && $USER != root && $(systemctl show -p User --value "$PU") = "$USER" ]]
cli(){ python3 "$PAYLOAD/prepare.py" cli --backup "$B" --target "$R" --user "$USER" --db "$2" "$1" >>"$B/migration.log" 2>&1; }
# Dynamic entry is already initialized. Version may be >1; never seed/recover/reset.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
# Never put the actual path in a curl process argument, stdout, manifest or Git.
curlp(){ local path=$1;shift;printf 'url = "%s"\n' "$BASE$path" | "${H[@]}" --config - "$@" 2>/dev/null; }
http(){ local want=$1 path=$2;shift 2;test "$(curlp "$path" "$@" -o /dev/null -w '%{http_code}')" = "$want"; }
http 200 /;http 200 /catalog/massovaya-kultura/kamennoe-serdtse;http 200 /catalog/massovaya-kultura/pesn-rycarskogo-serdca;http 200 "$ENTRY";http 200 /api/public/v1/sites/logos/bootstrap;http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
# Verify old public instance has no editor router before any stop/DDL.
test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:$PP/api/editor/researches)" = 404
# Only local, unique rehearsal DB, never a second cluster or live restore.
SCRATCH="logos_l10_rehearsal_$(openssl rand -hex 8)"; [[ $SCRATCH =~ ^logos_l10_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]]
printf '%s\n' "$SCRATCH" > "$B/rehearsal-db"
created=0;phase=pre;stopped=0
drop_scratch(){
 if ((created));then
  [[ $SCRATCH =~ ^logos_l10_rehearsal_[0-9a-f]{16}$ && $SCRATCH != "$DB" ]] || return 1
  test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$SCRATCH' AND backend_type='client backend'")" = 0 || return 1
  runuser -u postgres -- "$PG/dropdb" -w -h "$SOCK" -p "$PGPORT" "$SCRATCH" >>"$B/rehearsal.log" 2>&1 || return 1
  created=0
 fi
}
onexit(){
 local ec=$?;trap - EXIT
 if ((ec!=0));then
  drop_scratch || echo "LOGOS_L10_REHEARSAL_CLEANUP_REQUIRED backup=$B"
  rm -f -- "$B/service-env.json"
  if [[ $phase = pre ]];then
   if ((stopped));then
    if systemctl start "$PU" "$EU" && systemctl is-active --quiet "$PU" && systemctl is-active --quiet "$EU"; then
     echo "LOGOS_L10_STOPPED_BEFORE_LIVE_MIGRATION old_services_active backup=$B"
    else
     echo "LOGOS_L10_STOPPED_BEFORE_LIVE_MIGRATION old_services_restart_requires_check backup=$B"
    fi
   else
    echo "LOGOS_L10_PREFLIGHT_FAILED old_services_unchanged backup=$B"
   fi
  else
   echo "LOGOS_L10_STOPPED phase=$phase backup=$B; NO automated DB downgrade/restore. Preserve data; inspect private logs."
  fi
 fi
 exit "$ec"
}
trap onexit EXIT
# Capture the exact running service identities, runtime environment and the
# reversible two drop-in changes without creating any release/assets.
python3 "$PAYLOAD/prepare.py" capture --old "$OLD" --old-backend "$OLD_BACKEND" --target "$R" --backup "$B" --db "$DB" --role "$ROLE" --domain "$DOMAIN" --public-dropin "$P" --editor-dropin "$E" --public-pid "$PUBPID" --editor-pid "$EDPID" --pg-port "$PGPORT" --public-port "$PP" --editor-port "$EP" >"$B/capture.log" 2>&1
# Recheck same PIDs/cgroups and PSS just before the only permitted stop.
estimate_reclaim
cmp -s "$P" "$B/config/public.conf";cmp -s "$E" "$B/config/editor.conf"
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
stopped=1;systemctl stop "$EU" "$PU"
if systemctl is-active --quiet "$EU" || systemctl is-active --quiet "$PU";then exit 1;fi
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
wait_memory 393216 pre_backup
# An administrator could have changed the path during staging. Capture the
# final authoritative value after both services stop, without resetting it.
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
# Final consistent protected backup while both services are stopped.
freeze_old_layout "$DB"
schema_snapshot "$DB" "$B/live.schema"
snapshot_acl "$DB" "$B/live.acl"
snapshot_sequences "$DB" "$B/live.sequences"
snapshot "$DB" "$B/live.before"
# Record aggregate editor state without requiring that a specific draft
# remains private/v1; the owner may edit or publish before migration. All
# underlying rows are included in the exact old-column projection.
ro -d "$DB" -c "SELECT (SELECT count(*) FROM categories)||'|'||(SELECT count(*) FROM publications p WHERE NOT p.is_published AND p.archived_at IS NULL AND p.draft_version=1 AND EXISTS(SELECT 1 FROM publication_draft_revisions r WHERE r.publication_id=p.id AND r.version=1))" > "$B/private-counts.before"
[[ $(cat "$B/private-counts.before") =~ ^[0-9]+\|[0-9]+$ ]]
# Capture all currently published slugs and versions generically, not any
# private article IDs or titles. Preserve their exact full data via snapshot.
ro -d "$DB" -c "SELECT jsonb_build_array(slug,published_version)::text FROM publications WHERE is_published AND published_at<=now() ORDER BY slug" > "$B/public-routes.before"
test -s "$B/public-routes.before"
ro -d "$DB" -c "SELECT slug || '|' || published_version FROM publications WHERE slug IN ('kamennoe-serdtse','pesn-rycarskogo-serdca') AND is_published AND published_at<=now() ORDER BY slug" > "$B/articles.before"
awk -F'|' 'NF!=2 || $2 !~ /^[0-9]+$/ || $2<2 {bad=1} {seen[$1]++} END{exit bad || NR!=2 || seen["kamennoe-serdtse"]!=1 || seen["pesn-rycarskogo-serdca"]!=1}' "$B/articles.before"
while IFS= read -r table;do
 [[ $table =~ ^[a-z][a-z0-9_]*$ ]]
 test "$(ro -d "$DB" -c "SELECT count(*) FROM pg_tables WHERE schemaname='public' AND tablename='$table'")" = 0
done < "$PAYLOAD/new-tables.txt"
runuser -u postgres -- "$PG/pg_dump" -w -h "$SOCK" -p "$PGPORT" -Fc -d "$DB" > "$B/database.dump"
"$PG/pg_restore" --list "$B/database.dump" > "$B/database.list"
grep -q 'TABLE public publications' "$B/database.list"
tar -C "$STATIC" -cf "$B/static.tar" .
tar -tf "$B/static.tar" > "$B/static.list"
tar -C "$STATIC" -df "$B/static.tar" > "$B/static-compare.log" 2>&1
(cd "$B" && sha256sum database.dump static.tar > SHA256SUMS && sha256sum -c SHA256SUMS)
# Original staging floor, now after scoped stop and the verified fresh backup;
# no release source or assets existed before this gate.
wait_memory 262144 staging
test ! -e "$R"; test ! -e "$U"
install -d -m 0755 "$R" "$R/backend" "$R/frontend" "$U"
git -C "$G" archive "$BACKEND" | tar -x -C "$R/backend"
git -C "$F" archive "$FRONTEND" | tar -x -C "$R/frontend"
python3 "$PAYLOAD/prepare.py" stage --old "$OLD" --old-backend "$OLD_BACKEND" --target "$R" --assets "$U" --old-assets "$O" --payload "$PAYLOAD" --backup "$B" >"$B/staging.log" 2>&1
find "$R" "$U" -type d -exec chmod 0755 {} +;find "$R" "$U" -type f -exec chmod a+r {} +
test "$(readlink -f "$R/backend/static")" = "$STATIC"
test "$(readlink -f "$R/backend/.venv")" = "$(readlink -f "$OLD_BACKEND/backend/.venv")"
runuser -u "$USER" -- test -r "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/.venv/bin/python"
cli check "$DB"
cli check-disabled "$DB"
# Root-private hashes of the exact fresh logical dump and staged runtime;
# no SQL, package data, paths or credentials are printed. Capture before
# the pre-rehearsal memory gate, so hashing never substitutes for the floor.
hash_options=()
if "$PG/pg_restore" --help | grep -- '--restrict-key' >/dev/null;then
 hash_options=(--restrict-key=LogosL10ProofHashOnly20270102)
fi
for mode in schema-only data-only;do
 "$PG/pg_restore" "${hash_options[@]}" --"$mode" --file=- "$B/database.dump" | sha256sum | cut -d' ' -f1 > "$B/$mode.sha256"
done
printf '%s\n' "$BACKEND" "$BTREE" "$FRONTEND" "$FTREE" "$DELIVERY" > "$B/rehearsal-release"
ro -d "$DB" -c 'SHOW server_version_num' > "$B/rehearsal-pg-version"
"$PG/pg_restore" --version >> "$B/rehearsal-pg-version"
python3 "$PAYLOAD/prepare.py" runtime-proof --backup "$B" --target "$R" --repo "$G" --head "$BACKEND" --postgres-bin "$PG" > "$B/runtime.before"
# Reassert the existing 393216 KiB rehearsal floor after staging.
wait_memory 393216 pre_rehearsal
# Fresh PG14 restore from today's complete protected backup; prior L09 proof cannot be reused.
echo "L10 fresh isolated PG14 restore required"
test "$(ro -d postgres -c "SELECT count(*) FROM pg_database WHERE datname='$SCRATCH'")" = 0
ENC=$(ro -d "$DB" -c "SHOW server_encoding"); COL=$(ro -d "$DB" -c "SHOW lc_collate"); CTYPE=$(ro -d "$DB" -c "SHOW lc_ctype")
runuser -u postgres -- "$PG/createdb" -w -h "$SOCK" -p "$PGPORT" --template=template0 --owner="$ROLE" --encoding="$ENC" --lc-collate="$COL" --lc-ctype="$CTYPE" "$SCRATCH" >>"$B/rehearsal.log" 2>&1
created=1
runuser -u postgres -- "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -d postgres -v ON_ERROR_STOP=1 -c "REVOKE CONNECT ON DATABASE \"$SCRATCH\" FROM PUBLIC; GRANT CONNECT ON DATABASE \"$SCRATCH\" TO \"$ROLE\";" >>"$B/rehearsal.log" 2>&1
# Root opens protected dump. Serial pg_restore reads stdin; no --create,
# no --clean, no live target, no changes to global PostgreSQL settings.
cat "$B/database.dump" | runuser -u postgres -- env PGOPTIONS='-c work_mem=2MB -c maintenance_work_mem=32MB -c max_parallel_workers_per_gather=0' "$PG/pg_restore" -w -h "$SOCK" -p "$PGPORT" --exit-on-error --single-transaction --dbname="$SCRATCH" >>"$B/rehearsal.log" 2>&1
test "$(ro -d "$SCRATCH" -c 'SELECT version_num FROM alembic_version')" = logos_0023_research_registry
snapshot "$SCRATCH" "$B/rehearsal.before";cmp -s "$B/live.before" "$B/rehearsal.before"
schema_snapshot "$SCRATCH" "$B/rehearsal.before.schema";cmp -s "$B/live.schema" "$B/rehearsal.before.schema"
snapshot_acl "$SCRATCH" "$B/rehearsal.before.acl";cmp -s "$B/live.acl" "$B/rehearsal.before.acl"
snapshot_sequences "$SCRATCH" "$B/rehearsal.before.sequences";cmp -s "$B/live.sequences" "$B/rehearsal.before.sequences"
cli migrate "$SCRATCH";verify_new_state "$SCRATCH"
verify_additive_schema "$SCRATCH" rehearsal.after
snapshot "$SCRATCH" "$B/rehearsal.after";cmp -s "$B/rehearsal.before" "$B/rehearsal.after"
snapshot_acl "$SCRATCH" "$B/rehearsal.after.acl";cmp -s "$B/live.acl" "$B/rehearsal.after.acl"
snapshot_sequences "$SCRATCH" "$B/rehearsal.after.sequences";cmp -s "$B/live.sequences" "$B/rehearsal.after.sequences"
drop_scratch
# Record actual successful rehearsal before any stabilization wait. Compare
# metadata of the exact previously hashed runtime files; no second bulk hash.
python3 "$PAYLOAD/prepare.py" runtime-proof --backup "$B" --target "$R" --repo "$G" --head "$BACKEND" --postgres-bin "$PG" --metadata-only > "$B/runtime.after"
python3 "$PAYLOAD/prepare.py" verify-runtime-proof --backup "$B"
printf '%s\n' 'PG14 restore; revision0023; exact old columns/rows/sequences unchanged; exact additive schema and final migration defaults verified; no external grants; scratch removed' > "$B/rehearsal-result"
cp -- "$B/migration.log" "$B/rehearsal-migration.log"
(cd "$B" && sha256sum SHA256SUMS schema-only.sha256 data-only.sha256 rehearsal-release rehearsal-pg-version runtime.before runtime.after old-columns old-sequences live.schema live.acl live.sequences live.before rehearsal.before.schema rehearsal.before.acl rehearsal.before.sequences rehearsal.before rehearsal.after.schema rehearsal.after.schema.added rehearsal.after.acl rehearsal.after.sequences rehearsal.after articles.before public-routes.before private-counts.before rehearsal-migration.log rehearsal.log rehearsal-db rehearsal-result > rehearsal-proof.sha256)
wait_memory 393216 post_rehearsal
# The original live DB must still match its final backup just before forward DDL.
(cd "$B" && sha256sum -c SHA256SUMS && sha256sum -c rehearsal-proof.sha256 > rehearsal-proof-verify.log)
tar -C "$STATIC" -df "$B/static.tar" > "$B/static-pre-ddl.log" 2>&1
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
snapshot "$DB" "$B/live.pre-ddl";cmp -s "$B/live.before" "$B/live.pre-ddl"
schema_snapshot "$DB" "$B/live.pre-ddl.schema";cmp -s "$B/live.schema" "$B/live.pre-ddl.schema"
snapshot_acl "$DB" "$B/live.pre-ddl.acl";cmp -s "$B/live.acl" "$B/live.pre-ddl.acl"
snapshot_sequences "$DB" "$B/live.pre-ddl.sequences";cmp -s "$B/live.sequences" "$B/live.pre-ddl.sequences"
cmp -s "$P" "$B/config/public.conf";cmp -s "$E" "$B/config/editor.conf"
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
# Final heavy work is complete. A read-only lightweight guard captures the
# revision, other DB clients and write counters. While Logos stays stopped,
# wait up to 600s for the ORIGINAL floor AFTER these final checks. Recheck
# only the lightweight guard, then memory immediately, with no heavy work
# between successful memory gate and live DDL. Unexpected writes/clients
# or revision change must fail closed rather than continue.
final_db_guard(){
 ro -d "$DB" -c "SELECT version_num || '|' || (SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND backend_type='client backend' AND pid<>pg_backend_pid()) || '|' || tup_inserted || '|' || tup_updated || '|' || tup_deleted || '|' || COALESCE(stats_reset::text,'none') FROM alembic_version CROSS JOIN pg_stat_database WHERE datname=current_database()"
}
FINAL_DB=$(final_db_guard)
[[ $FINAL_DB =~ ^logos_0023_research_registry\|0\|[0-9]+\|[0-9]+\|[0-9]+\|[^[:cntrl:]]+$ ]] || { echo "Final DB guard: revision or concurrent client changed; no migration"; exit 1; }
wait_final_gate(){
 local i observed available
 for i in $(seq 0 120);do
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
  if ((i==0 || i==120));then
   available=$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)
   printf 'Memory gate final_ddl: %s KiB available (required 393216)\n' "$available"
  fi
  if ((i<120));then sleep 5;fi
 done
 echo "Memory gate final_ddl timed out; no live migration"
 return 1
}
wait_final_gate
phase=database
cli migrate "$DB";verify_new_state "$DB"
verify_additive_schema "$DB" live.after
snapshot "$DB" "$B/live.after";cmp -s "$B/live.before" "$B/live.after"
snapshot_acl "$DB" "$B/live.after.acl";cmp -s "$B/live.acl" "$B/live.after.acl"
snapshot_sequences "$DB" "$B/live.after.sequences";cmp -s "$B/live.sequences" "$B/live.after.sequences"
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
for path in / /catalog /catalog/massovaya-kultura/kamennoe-serdtse /catalog/massovaya-kultura/pesn-rycarskogo-serdca /sitemap.xml /robots.txt /api/public/v1/sites/logos/bootstrap /api/public/v1/sites/logos/settings;do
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
for suffix in /categories /settings /collections /drafts;do http 200 "$ENTRY$suffix";done
if [[ $ENTRY != /editor ]];then for path in /editor /editor/ /editor/settings;do http 404 "$path";done;fi
http 404 /not-a-logos-page-l10
http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/article-imports/current -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/researches -H 'Sec-Fetch-Site: same-origin'
for route in notes research-sources methodology/direction;do
 http 401 "/api/editor/$route" -H 'Sec-Fetch-Site: same-origin'
 test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PP/api/editor/$route")" = 404
done
# External AI09 integration remains OFF; no grant issuance or external calls.
http 404 /api/editor/integrations/sites-grants -H 'Sec-Fetch-Site: same-origin'
http 404 /api/integrations/logos/v1/site-info
test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:$EP/api/editor/integrations/sites-grants)" = 404
test "$(curl -sS --max-time 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:$EP/api/integrations/logos/v1/site-info)" = 404
# Confirm both current public articles and SSR-native image link without
# changing editorial data. Versions captured immediately before DDL must
# remain current (or a legitimate newer revision after services resume).
for slug in kamennoe-serdtse pesn-rycarskogo-serdca;do
 curlp "/api/public/v1/sites/logos/publications/$slug" --fail > "$B/article-$slug.json"
 curlp "/catalog/massovaya-kultura/$slug" --fail > "$B/article-$slug.html"
done
python3 - "$B" <<'PYARTICLES' > "$B/public-image-urls"
import json,pathlib,re,sys
from html.parser import HTMLParser
b=pathlib.Path(sys.argv[1]);versions=dict(line.strip().split('|') for line in (b/'articles.before').read_text().splitlines())
uuid=r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
class Links(HTMLParser):
 def __init__(self):super().__init__();self.urls=[]
 def handle_starttag(self,tag,attrs):
  if tag=='a':
   a=dict(attrs)
   if a.get('class')=='article-image-zoom':
    u=a.get('href','')
    assert re.fullmatch(r'/api/public/v1/sites/logos/publications/'+uuid+r'/images/'+uuid,u)
    self.urls.append(u)
for slug,expected in versions.items():
 item=json.loads((b/f'article-{slug}.json').read_text())['item']
 assert item['slug']==slug and int(item['published_version'])>=int(expected)
 assert 'class="article-image-zoom"' not in item['content']
 links=Links();links.feed((b/f'article-{slug}.html').read_text())
 if links.urls: print(links.urls[0])
# Stone contains published illustrations. At least one real SSR link must exist.
stone=Links();stone.feed((b/'article-kamennoe-serdtse.html').read_text());assert stone.urls
PYARTICLES
while IFS= read -r url;do
 test "$(curlp "$url" --head --fail -o /dev/null -w '%{http_code}')" = 200
done < "$B/public-image-urls"

# Check every published material captured at backup time, including new
# rubrics/articles, without storing or printing response content. Canonical
# category is taken from the current public API, not a hardcoded identifier.
python3 - "$B/public-routes.before" <<'PYGENERIC' > "$B/public-route-checks"
import json,sys
from urllib.parse import quote
for line in open(sys.argv[1]):
 slug,version=json.loads(line)
 assert isinstance(slug,str) and slug and slug not in ('.','..') and not any(c in slug for c in ('/','\\')) and not any(ord(c)<32 for c in slug)
 assert type(version) is int and version>=0
 print(quote(slug,safe=''),version)
PYGENERIC
while read -r slug expected;do
 path=$(curlp "/api/public/v1/sites/logos/publications/$slug" --fail | python3 -c '
import json,sys
from urllib.parse import quote,unquote
item=json.load(sys.stdin)["item"]
assert item["slug"]==unquote(sys.argv[1]) and int(item["published_version"])>=int(sys.argv[2])
category=(item.get("category") or {}).get("slug") or "materials"
assert isinstance(category,str) and category not in ("",".","..") and "/" not in category and "\\" not in category and not any(ord(c)<32 for c in category)
print("/catalog/"+quote(category,safe="")+"/"+sys.argv[1])' "$slug" "$expected")
 http 200 "$path"
done < "$B/public-route-checks"
printf 'Generic published routes verified: %s\n' "$(wc -l < "$B/public-route-checks")"
http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin'
http 403 /api/editor/me -H 'Origin: https://invalid.example'
test "$(readlink -f "$CUR")" = "$U"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = "$NEW_REVISION"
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
printf 'LOGOS_L10_OK\nBACKEND=%s\nFRONTEND=%s\nDB=%s\nBACKUP=%s\nRELEASE=%s\n' "$BACKEND" "$FRONTEND" "$NEW_REVISION" "$B" "$TAG"
