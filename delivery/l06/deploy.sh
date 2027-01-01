#!/bin/bash
# L06 frontend-only. Existing L05 backend, DB, venv, static and Nginx remain in place.
set -Eeuo pipefail
umask 077
set +x
export PYTHONOPTIMIZE=0
[[ ${LOGOS_L06_APPLY:-} = YES ]] || { echo 'LOGOS_L06_NOT_AUTHORIZED'; exit 2; }
PAYLOAD=$(cd "$(dirname "$0")" && pwd -P)
[[ -f $PAYLOAD/manifest.json && ! -L $PAYLOAD/manifest.json ]] || { echo 'LOGOS_L06_NOT_SEALED'; exit 2; }
G=$(readlink -f "${1:?backend git directory}"); DELIVERY=${2:?pinned verified delivery commit}
F=/home/projects/logos/frontend
OLD=/home/projects/logos/releases/l05-41821bc0-072acbe8
O=/var/www/logos/releases/l05-41821bc0-072acbe8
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
read_runtime(){ set +u; source "$RUNTIME"; set -u; printf '%s\n%s\n' "${DEPLOY_HOST:-}" "${DEPLOY_DOMAIN:-}"; }
mapfile -t runtime < <(read_runtime); [[ ${#runtime[@]} = 2 ]]
HOST=${runtime[0]}; DOMAIN=${runtime[1]}; unset runtime
[[ -n $HOST && $(hostname) = "$HOST" && $DOMAIN =~ ^[a-z0-9][a-z0-9.-]+$ ]]
BASE="https://$DOMAIN"; H=(curl -sS --max-time 15 --noproxy "$DOMAIN" --resolve "$DOMAIN:443:127.0.0.1")
mapfile -t manifest < <(python3 "$PAYLOAD/prepare.py" info --payload "$PAYLOAD")
[[ ${#manifest[@]} = 10 ]]
BACKEND=${manifest[0]}; BTREE=${manifest[1]}; BCH=${manifest[2]}; BCI=${manifest[3]}
FRONTEND=${manifest[4]}; FTREE=${manifest[5]}; FCH=${manifest[6]}; FCI=${manifest[7]}; TAG=${manifest[8]}; ASSETBYTES=${manifest[9]}; unset manifest
for sha in "$BACKEND" "$BTREE" "$BCH" "$FRONTEND" "$FTREE" "$FCH"; do [[ $sha =~ ^[0-9a-f]{40}$ ]];done
[[ "$BCI" =~ ^[0-9]+$ && "$FCI" =~ ^[0-9]+$ && "$ASSETBYTES" =~ ^[0-9]+$ ]]
test "$BACKEND" = 41821bc09a93c39387004df5ec50fce8c53909ea
test "$TAG" = "l06-${BACKEND:0:8}-${FRONTEND:0:8}"
R=/home/projects/logos/releases/$TAG; U=/var/www/logos/releases/$TAG
exec 9>/run/lock/logos-l06-deploy.lock; flock -n 9
test ! -e "$R";test ! -e "$U";test -d "$OLD/backend";test -d "$O";test -L "$CUR";test "$(readlink -f "$CUR")" = "$O"
test "$(git -C "$G" rev-parse "$DELIVERY^1")" = "$BACKEND"
test "$(git -C "$G" rev-list --parents -n1 "$DELIVERY" | wc -w)" = 2
git -C "$G" diff --name-only "$BACKEND" "$DELIVERY" | awk 'BEGIN{n=0} {if($0 !~ /^delivery\/l06\//)exit 1;n++} END{if(!n)exit 1}'
for f in deploy.sh prepare.py manifest.json;do git -C "$G" show "$DELIVERY:delivery/l06/$f" | cmp -s - "$PAYLOAD/$f";done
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
for f in "$P" "$E";do test ! -L "$f";test "$(stat -c %u "$f")" = 0;done
for u in "$PU" "$EU";do systemctl is-active --quiet "$u";test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD/backend";done
grep -Fq '@logos_editor_candidate' "$N";grep -Fq 'error_page 404 = @logos_editor_candidate;' "$N"
grep -Fq "proxy_pass http://127.0.0.1:$PP;" "$N";grep -Fq "proxy_pass http://127.0.0.1:$EP;" "$N"
python3 "$PAYLOAD/prepare.py" backend --backend "$OLD/backend" --git "$G" --head "$BACKEND"
STATIC=$(readlink -f "$OLD/backend/static");VENV=$(readlink -f "$OLD/backend/.venv");test -d "$STATIC";test -d "$VENV"
"$PG/psql" --version | grep -q ' 14\.'
# Read-only PostgreSQL checks; no migration, no schema/data/session changes and no credential capture.
ro(){ runuser -u postgres -- env PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=15000 -c work_mem=2MB' "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -At "$@"; }
test "$(ro -d "$DB" -c "SELECT current_setting('server_version_num')::integer / 10000")" = 14
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
OLDBYTES=$(du -sb "$O" | awk 'END{print $1}');[[ $OLDBYTES =~ ^[0-9]+$ ]]
python3 "$PAYLOAD/prepare.py" space --require /home/projects/logos/releases "$((ASSETBYTES+67108864))" --require /var/www/logos/releases "$((OLDBYTES+ASSETBYTES+67108864))" --require /var/backups 1048576
awk '/^MemAvailable:/{available=$2} END{exit !(available>=196608)}' /proc/meminfo
STAMP=$(date -u +%Y%m%dT%H%M%SZ);B=/var/backups/logos-l06-before-$STAMP
test ! -e "$B";install -d -m 0700 "$B" "$B/config"
nginx -t >"$B/nginx-preflight.log" 2>&1
# Scoped backup: existing frontend config/pointer and ingress/env hashes. No DB/static writes or unnecessary copy of user media.
cp -aL "$P" "$B/config/public.conf";cp -aL "$E" "$B/config/editor.conf"
printf '%s\n' "$(readlink "$CUR")" > "$B/config/current.txt"
sha256sum "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env > "$B/config/unchanged.sha256"
PMODE=$(stat -c %a "$P");EMODE=$(stat -c %a "$E")
install -d -m 0755 "$R" "$R/frontend" "$U"
git -C "$F" archive "$FRONTEND" | tar -x -C "$R/frontend"
PUBPID=$(systemctl show -p MainPID --value "$PU"); EDPID=$(systemctl show -p MainPID --value "$EU")
[[ $PUBPID =~ ^[0-9]+$ && $EDPID =~ ^[0-9]+$ && $PUBPID -gt 1 && $EDPID -gt 1 ]]
USER=$(systemctl show -p User --value "$EU");[[ -n $USER && $USER != root && $(systemctl show -p User --value "$PU") = "$USER" ]]
python3 "$PAYLOAD/prepare.py" live --old "$OLD" --target "$R" --assets "$U" --old-assets "$O" --payload "$PAYLOAD" --backup "$B" --db "$DB" --domain "$DOMAIN" --public-dropin "$P" --editor-dropin "$E" --public-pid "$PUBPID" --editor-pid "$EDPID" --pg-port "$PGPORT" --public-port "$PP" --editor-port "$EP" >"$B/staging.log" 2>&1
find "$R" "$U" -type d -exec chmod 0755 {} +;find "$R" "$U" -type f -exec chmod a+r {} +
for mode in public editor;do runuser -u "$USER" -- test -r "$R/dist-$mode/index.html";done
test "$(readlink -f "$OLD/backend/static")" = "$STATIC";test "$(readlink -f "$OLD/backend/.venv")" = "$VENV"
read_entry(){
 ro -d "$DB" -c 'SELECT path,version FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$1"
 IFS='|' read -r ENTRY VERSION < "$1"
 [[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ && $VERSION =~ ^[0-9]+$ ]]
}
# The private path is held only in root memory/files; no argv, stdout or public manifest.
curlp(){ local path=$1;shift;printf 'url = "%s"\n' "$BASE$path" | "${H[@]}" --config - "$@" 2>/dev/null; }
http(){ local want=$1 path=$2;shift 2;test "$(curlp "$path" "$@" -o /dev/null -w '%{http_code}')" = "$want"; }
read_entry "$B/entry.before"
verify_assets(){
 local phase=$1 assets=$2
 curlp / --fail > "$B/$phase.public.html"
 curlp "$ENTRY" --fail -D "$B/$phase.editor.headers" > "$B/$phase.editor.html"
 grep -qi no-store "$B/$phase.editor.headers";grep -qi noindex "$B/$phase.editor.headers"
 python3 - "$PAYLOAD/prepare.py" "$PAYLOAD/manifest.json" "$B" "$assets" "$phase" "$B/entry.active" <<'PY' > "$B/$phase.asset-urls"
import importlib.util,json,pathlib,sys
sp=importlib.util.spec_from_file_location('prep',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
report=json.load(open(sys.argv[2]));b=pathlib.Path(sys.argv[3]);assets=pathlib.Path(sys.argv[4]);phase=sys.argv[5]
entry=pathlib.Path(sys.argv[6]).read_text().split('|',1)[0].strip()
public=(b/(phase+'.public.html')).read_text();editor=(b/(phase+'.editor.html')).read_text()
assert 'name="logos-editor-entry-path"' not in public
if entry!='/editor':assert entry not in public
assert f'name="logos-editor-entry-path" content="{entry}"' in editor
expected={}
for mode,html in (('public',public),('editor',editor)):
 p=m.Entries();p.feed(html)
 old=report['previous_entries'][mode]
 new={raw:report['files']['dist-'+mode+'/'+raw]['sha256'] for raw in report['entries'][mode]}
 assert set(old if phase=='before' else new)<=p.assets
 for raw,sha in old.items():
  if raw in expected:assert expected[raw]==sha
  expected[raw]=sha
 if phase!='before':
  for raw,sha in new.items():
   if raw in expected:assert expected[raw]==sha
   expected[raw]=sha
for raw,sha in sorted(expected.items()):
 p=m.regular(assets,m.safe_rel(raw,m.ASSET_PREFIXES));assert m.digest(p)==sha;print('/'+raw,sha)
PY
 while read -r path expected;do test "$(curlp "$path" --fail | sha256sum | cut -d' ' -f1)" = "$expected";done < "$B/$phase.asset-urls"
}
cp "$B/entry.before" "$B/entry.active"
http 200 /;http 200 "$ENTRY";http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
verify_assets before "$O"
# Ensure staging did not disturb the current service configuration/pointer.
cmp -s "$P" "$B/config/public.conf";cmp -s "$E" "$B/config/editor.conf"
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
test "$(readlink -f "$CUR")" = "$O"
wait_ready(){ local ok=0;for i in $(seq 1 30);do if http 200 / && http 200 "$ENTRY";then ok=1;break;fi;sleep 1;done;test "$ok" = 1; }
switch_started=0
onexit(){
 local ec=$?;trap - EXIT
 if ((ec!=0 && switch_started));then
  # Frontend-only rollback is safe: never restore/downgrade DB, never reset editor path or sessions.
  set +e
  local failed=0
  systemctl stop "$EU" "$PU" || failed=1
  install -m "$PMODE" "$B/config/public.conf" "$P" || failed=1
  install -m "$EMODE" "$B/config/editor.conf" "$E" || failed=1
  ln -s "$O" "$CUR.rollback-$STAMP" && mv -Tf "$CUR.rollback-$STAMP" "$CUR" || failed=1
  systemctl daemon-reload || failed=1
  systemctl start "$PU" "$EU" || failed=1
  read_entry "$B/entry.rollback" && wait_ready || failed=1
  if ((failed==0));then echo "LOGOS_L06_FRONTEND_ROLLED_BACK backup=$B";else echo "LOGOS_L06_RECOVERY_REQUIRED backup=$B";fi
 elif ((ec!=0));then echo "LOGOS_L06_STOPPED_BEFORE_SWITCH backup=$B";fi
 exit "$ec"
}
trap onexit EXIT
switch_started=1
systemctl stop "$EU" "$PU"
if systemctl is-active --quiet "$EU" || systemctl is-active --quiet "$PU";then exit 1;fi
# Last authoritative current entry and DB revision, while Logos services stopped. No DB writes.
read_entry "$B/entry.before-switch"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
install -m "$PMODE" "$B/public.next" "$P";install -m "$EMODE" "$B/editor.next" "$E"
systemctl daemon-reload
for u in "$PU" "$EU";do test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD/backend";done
ln -s "$U" "$CUR.next-$STAMP";mv -Tf "$CUR.next-$STAMP" "$CUR"
systemctl start "$PU" "$EU"
read_entry "$B/entry.active"
wait_ready
# A legitimate administrator can change the address after startup; never reset or leak it.
if ! cmp -s "$B/entry.before-switch" "$B/entry.active";then echo 'LOGOS_L06_ENTRY_CHANGED_CONCURRENTLY';fi
for path in / /catalog /sitemap.xml /robots.txt /api/public/v1/sites/logos/bootstrap /api/public/v1/sites/logos/settings;do http 200 "$path";done
verify_assets after "$U"
for suffix in /categories /settings /collections /drafts/5b82b7bf-0463-4f27-9c38-31cffc8dfcc0;do http 200 "$ENTRY$suffix";done
if [[ $ENTRY != /editor ]];then for path in /editor /editor/ /editor/settings;do http 404 "$path";done;fi
http 404 /not-a-logos-page-l06
http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin'
http 403 /api/editor/me -H 'Origin: https://invalid.example'
test "$(readlink -f "$CUR")" = "$U"
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0021_initial_draft
test "$(readlink -f "$OLD/backend/static")" = "$STATIC";test "$(readlink -f "$OLD/backend/.venv")" = "$VENV"
for u in "$PU" "$EU" nginx.service;do systemctl is-active --quiet "$u";done
after_pub=$(systemctl show -p MainPID --value "$PU");after_edt=$(systemctl show -p MainPID --value "$EU")
# Verify effective service environments without credentials or DB mutation.
python3 - "$PAYLOAD/prepare.py" "$OLD" "$R" "$after_pub" "$after_edt" "$DOMAIN" <<'PY'
import importlib.util,pathlib,sys,types
sp=importlib.util.spec_from_file_location('prep',sys.argv[1]);m=importlib.util.module_from_spec(sp);sp.loader.exec_module(m)
args=types.SimpleNamespace(pg_port=5432,db='logos_public')
m.validate_service_pair(args,m.service_env(int(sys.argv[4])),m.service_env(int(sys.argv[5])),pathlib.Path(sys.argv[3]),sys.argv[6])
PY
sha256sum -c "$B/config/unchanged.sha256" >>"$B/config-check.log"
nginx -t > "$B/nginx-postflight.log" 2>&1
python3 "$PAYLOAD/prepare.py" backend --backend "$OLD/backend" --git "$G" --head "$BACKEND"
trap - EXIT
printf 'LOGOS_L06_OK\nBACKEND=%s (unchanged)\nFRONTEND=%s\nDB=logos_0021_initial_draft (unchanged)\nBACKUP=%s\n' "$BACKEND" "$FRONTEND" "$B"
