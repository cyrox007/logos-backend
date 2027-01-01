#!/bin/bash
# Logos L04 only: approved backend #34 and frontend #25. Run as the existing authorized root operator.
set -Eeuo pipefail
umask 077
set +x
BACKEND=bad25e9ac6d42a940a16c2d2bbdc5c6805cc34a7; FRONTEND=8fd6d259bf9bdf0647c206923ff9a08685936344
BTREE=f6d032be07be8fd2977a4a8d6c02a77f3d90f517; FTREE=165629391b8ee1c2499a05913174f386b930d43d
PAYLOAD=$(cd "$(dirname "$0")" && pwd -P)
G=${1:?backend git directory}; DELIVERY=${2:?verified delivery commit}
G=$(readlink -f "$G"); F=/home/projects/logos/frontend
OLD=/home/projects/logos/releases/l03-ffee7a07-4d865b9f; O=/var/www/logos/releases/l03-ffee7a07-4d865b9f
R=/home/projects/logos/releases/l04-bad25e9a-8fd6d259; U=/var/www/logos/releases/l04-bad25e9a-8fd6d259; CUR=/var/www/logos/current
P=/etc/systemd/system/logos-public.service.d/90-l01-release.conf; E=/etc/systemd/system/logos-editor.service.d/90-l01-release.conf
N=/etc/nginx/snippets/logos-editor.conf; NP=/etc/nginx/snippets/logos-public-api.conf
PU=logos-public.service; EU=logos-editor.service; PG=/usr/lib/postgresql/14/bin; SOCK=/var/run/postgresql; DB=logos_public; PGPORT=5432; PP=18742; EP=18743
RUNTIME=/root/logos-l03-runtime.env
[[ $(id -u) = 0 && -f $RUNTIME && ! -L $RUNTIME && $(stat -c %u "$RUNTIME") = 0 ]]
mode=$(stat -c %a "$RUNTIME"); (( (8#$mode & 077) == 0 ))
# Read the previously installed protected runtime config without logging it. Do not retain old release variables.
read_runtime(){ set +u; source "$RUNTIME"; set -u; printf '%s\n%s\n' "${DEPLOY_HOST:-}" "${DEPLOY_DOMAIN:-}"; }
mapfile -t runtime < <(read_runtime)
HOST=${runtime[0]:-}; DOMAIN=${runtime[1]:-}; unset runtime
[[ -n $HOST && $(hostname) = "$HOST" && $DOMAIN =~ ^[a-z0-9][a-z0-9.-]+$ ]]
BASE="https://$DOMAIN"; H=(curl -sS --max-time 10 --resolve "$DOMAIN:443:127.0.0.1")
[[ "$DELIVERY" =~ ^[0-9a-f]{40}$ && $G = /home/projects/logos/backend ]]
test "$(git -C "$G" rev-parse "$DELIVERY^1")" = "$BACKEND"; test "$(git -C "$G" rev-parse "$BACKEND^{tree}")" = "$BTREE"
ci(){ curl -fsS --max-time 20 "https://api.github.com/repos/$1/actions/runs/$2" | python3 -c 'import json,sys;r=json.load(sys.stdin);assert r["status"]=="completed" and r["conclusion"]=="success" and r["head_sha"]==sys.argv[1]' "$3"; }
ci cyrox007/logos-backend 53132721271 41e5f6ff2485f4fec15796c4e4fa2cd737804ee1
ci cyrox007/logos-frontend 53134807549 "$FRONTEND"
# Exact frontend source only, even when master has advanced. No checkout or Node build on the VPS.
git -C "$F" fetch --no-tags origin refs/heads/master
git -C "$F" merge-base --is-ancestor "$FRONTEND" FETCH_HEAD
test "$(git -C "$F" rev-parse "$FRONTEND^{tree}")" = "$FTREE"
exec 9>/run/lock/logos-l04-deploy.lock; flock -n 9
test -d "$OLD/backend"; test -d "$O"; test "$(readlink -f "$CUR")" = "$O"
test ! -e "$R"; test ! -e "$U"
for f in "$P" "$E" "$N" "$NP" /etc/logos-web.env /etc/logos-editor.env; do test -f "$f";done
for u in "$PU" "$EU";do systemctl is-active --quiet "$u";test "$(systemctl show -p WorkingDirectory --value "$u")" = "$OLD/backend";done
for x in pg_dump pg_restore psql;do "$PG/$x" --version | grep -q ' 14\.';done
ro(){ runuser -u postgres -- env PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=10000' "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -At "$@"; }
ROLE=$(ro -d "$DB" -c 'SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname=current_database()')
[[ $ROLE =~ ^[a-zA-Z0-9_]+$ ]];test "$(ro -d "$DB" -c "SELECT current_setting('listen_addresses')")" = localhost
test "$(ro -d "$DB" -c "SELECT current_setting('server_version_num')::integer / 10000")" = 14
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0019_reading_context
# Require reasonable room, not an arbitrary minimum free-memory rule. Staging uses compiled artifacts.
for p in /home/projects/logos/releases /var/www/logos/releases /var/backups;do test "$(df -Pk "$p" | awk 'END{print $4}')" -ge 524288;done
STAMP=$(date -u +%Y%m%dT%H%M%SZ);B=/var/backups/logos-l04-before-$STAMP
install -d -m 0700 "$B" "$B/config"
nginx -t >"$B/nginx-preflight.log" 2>&1
cp -aL "$P" "$B/config/public.conf";cp -aL "$E" "$B/config/editor.conf";cp -aL "$N" "$B/config/nginx-editor.conf";cp -aL "$NP" "$B/config/nginx-public.conf"
cp -a /etc/logos-web.env /etc/logos-editor.env "$B/config/";printf '%s\n' "$(readlink "$CUR")" > "$B/config/current.txt"
# Keep old source, old asset union, and existing static files; no deletion. Stage exact directories.
install -d -m 0755 "$R" "$R/backend" "$R/frontend" "$U"
git -C "$G" archive "$BACKEND" | tar -x -C "$R/backend"
git -C "$F" archive "$FRONTEND" | tar -x -C "$R/frontend"
PUBPID=$(systemctl show -p MainPID --value "$PU"); EDPID=$(systemctl show -p MainPID --value "$EU")
[[ $PUBPID =~ ^[0-9]+$ && $EDPID =~ ^[0-9]+$ && $PUBPID -gt 1 && $EDPID -gt 1 ]]
USER=$(systemctl show -p User --value "$EU");[[ -n $USER && $USER != root && $(systemctl show -p User --value "$PU") = "$USER" ]]
python3 "$PAYLOAD/prepare.py" live --old "$OLD" --target "$R" --assets "$U" --old-assets "$O" --payload "$PAYLOAD" --backup "$B" --db "$DB" --role "$ROLE" --public-dropin "$P" --editor-dropin "$E" --editor-nginx "$N" --public-nginx "$NP" --public-pid "$PUBPID" --editor-pid "$EDPID" --pg-port "$PGPORT" --public-port "$PP" --editor-port "$EP" >"$B/staging.log" 2>&1 || { echo "LOGOS_L04_PREFLIGHT_STOPPED backup=$B";exit 1; }
find "$R" "$U" -type d -exec chmod 0755 {} +;find "$R" "$U" -type f -exec chmod a+r {} +
runuser -u "$USER" -- test -r "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/static";runuser -u "$USER" -- test -x "$R/backend/.venv/bin/python"
cli(){ python3 "$PAYLOAD/prepare.py" cli --backup "$B" --target "$R" --user "$USER" "$1" >>"$B/migration.log" 2>&1; }
cli check
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
http(){ local want=$1 path=$2;shift 2;test "$("${H[@]}" "$@" -o /dev/null -w '%{http_code}' "$BASE$path" 2>/dev/null)" = "$want"; }
http 200 /;http 200 "$ENTRY";http 200 /api/public/v1/sites/logos/bootstrap;http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin'
# No live writes before the backup. Existing services restart only if migration has not started.
phase=pre; stopped=0; nginx_pending=0
onexit(){ local ec=$?;trap - EXIT;if (( ec!=0 ));then
  if (( nginx_pending ));then install -m "$(stat -c %a "$B/config/nginx-editor.conf")" "$B/config/nginx-editor.conf" "$N";nginx -t >>"$B/nginx-recovery.log" 2>&1 || true;fi
  if [[ $phase = pre && $stopped = 1 ]];then systemctl start "$PU" "$EU" || true;echo "LOGOS_L04_STOPPED_BEFORE_MIGRATION old_services_restart_attempted backup=$B"
  else echo "LOGOS_L04_STOPPED phase=$phase backup=$B; NO automated DB downgrade/restore. Preserve existing data; inspect private logs.";fi
fi;exit "$ec"; }
trap onexit EXIT
stopped=1;systemctl stop "$EU" "$PU"
if systemctl is-active --quiet "$EU" || systemctl is-active --quiet "$PU";then exit 1;fi
test "$(ro -d postgres -c "SELECT count(*) FROM pg_stat_activity WHERE datname='$DB' AND backend_type='client backend'")" = 0
runuser -u postgres -- "$PG/pg_dump" -w -h "$SOCK" -p "$PGPORT" -Fc -d "$DB" > "$B/database.dump"
"$PG/pg_restore" --list "$B/database.dump" > "$B/database.list"
grep -q 'TABLE public publications' "$B/database.list"
(cd "$B" && sha256sum database.dump > SHA256SUMS && sha256sum -c SHA256SUMS)
phase=database
cli migrate
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0020_editor_entry
test "$(ro -d "$DB" -c 'SELECT version::text FROM editor_entry_settings WHERE id=1 AND path IS NULL')" = 0
# Static compatibility with current private path before initializing the new DB setting.
phase=static_release
install -m 0644 "$B/public.next" "$P";install -m 0644 "$B/editor.static.next" "$E";systemctl daemon-reload
for u in "$PU" "$EU";do test "$(systemctl show -p WorkingDirectory --value "$u")" = "$R/backend";done
ln -s "$U" "$CUR.next-$STAMP";mv -Tf "$CUR.next-$STAMP" "$CUR"
systemctl start "$PU" "$EU"
wait_ready(){ local ok=0;for i in $(seq 1 30);do if http 200 / && http 200 "$ENTRY";then ok=1;break;fi;sleep 1;done;test "$ok" = 1; }
wait_ready
"${H[@]}" --fail "$BASE/" >"$B/public.html" 2>/dev/null
"${H[@]}" --fail -D "$B/editor.headers" "$BASE$ENTRY" >"$B/editor.html" 2>/dev/null
grep -Fq 'app.9f56d237.js' "$B/public.html";grep -Fq 'app.17cdd2b9.js' "$B/editor.html";grep -Fq "name=\"logos-editor-entry-path\" content=\"$ENTRY\"" "$B/editor.html";grep -qi no-store "$B/editor.headers"
http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin'
phase=seed
cli seed;cli seed_check
test "$(ro -d "$DB" -c 'SELECT version::text FROM editor_entry_settings WHERE id=1 AND path IS NOT NULL')" = 1
# Scoped ingress change only. Until nginx config is reloaded and dynamic editor is enabled,
# the currently working static path is still valid. No global Nginx or other-service changes.
phase=ingress
nginx_pending=1;install -m "$(stat -c %a "$N")" "$B/nginx.next" "$N"
nginx -t >"$B/nginx-next.log" 2>&1
systemctl reload nginx.service;nginx_pending=0
wait_ready
phase=dynamic
install -m 0644 "$B/editor.dynamic.next" "$E";systemctl daemon-reload;systemctl restart "$EU"
wait_ready
# Only read HTTP, never create a real QR/login/account or change the address.
for path in / /catalog /sitemap.xml /robots.txt /api/public/v1/sites/logos/bootstrap /api/public/v1/sites/logos/settings;do
 test "$("${H[@]}" -o "$B/public-check" -w '%{http_code}' "$BASE$path" 2>/dev/null)" = 200
 if [[ $ENTRY != /editor ]];then ! grep -Fq -- "$ENTRY" "$B/public-check";fi
done
"${H[@]}" --fail -D "$B/editor.headers" "$BASE$ENTRY" >"$B/editor.html" 2>/dev/null
grep -Fq 'app.17cdd2b9.js' "$B/editor.html";grep -Fq "name=\"logos-editor-entry-path\" content=\"$ENTRY\"" "$B/editor.html";grep -qi no-store "$B/editor.headers";grep -qi noindex "$B/editor.headers"
for suffix in /categories /settings /collections /drafts/5b82b7bf-0463-4f27-9c38-31cffc8dfcc0;do http 200 "$ENTRY$suffix";done
if [[ $ENTRY != /editor ]];then for path in /editor /editor/ /editor/settings;do http 404 "$path";done;fi
http 404 /not-a-logos-page-l04
http 401 /api/editor/me -H 'Sec-Fetch-Site: same-origin';http 401 /api/editor/settings/entry -H 'Sec-Fetch-Site: same-origin';http 403 /api/editor/me -H 'Origin: https://invalid.example'
for path in /js/app.9f56d237.js /js/app.17cdd2b9.js /js/app.95518aac.js /js/app.8fbe0aed.js;do
 test "$("${H[@]}" --fail "$BASE$path" 2>/dev/null | sha256sum | cut -d' ' -f1)" = "$(sha256sum "$U$path" | cut -d' ' -f1)"
done
test "$(readlink -f "$CUR")" = "$U";test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = logos_0020_editor_entry
cli seed_check
for u in "$PU" "$EU" nginx.service;do systemctl is-active --quiet "$u";done
# Keep the config backup, DB dump, old code/assets and private logs; the copied live env is no longer needed.
rm -f -- "$B/service-env.json"
trap - EXIT;printf 'LOGOS_L04_OK\nBACKEND=%s\nFRONTEND=%s\nDB=logos_0020_editor_entry\nBACKUP=%s\n' "$BACKEND" "$FRONTEND" "$B"
