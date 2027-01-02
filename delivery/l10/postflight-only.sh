set -Eeuo pipefail
umask 077
set +x
export PYTHONOPTIMIZE=0
cd /tmp
B0=/var/backups/logos-l10-before-20270102T113400Z
G=/home/projects/logos/backend
D=3f06d8c629ee4904cb153510131c69735dc8c1eb
BACKEND=3dc1c6d7e0cdb3265a72f43c81d900bb3c2a8e61
FRONTEND=2b9f00d80bf2ee1e22aee1a69c07d52bb247e94e
NEW_REVISION=logos_0029_note_transfer
OLD=/home/projects/logos/releases/l09-4314d945-51d78cc0-r02
R=/home/projects/logos/releases/l10-3dc1c6d7-2b9f00d8
U=/var/www/logos/releases/l10-3dc1c6d7-2b9f00d8
CUR=/var/www/logos/current
PU=logos-public.service;EU=logos-editor.service
PG=/usr/lib/postgresql/14/bin;SOCK=/var/run/postgresql;DB=logos_public;PGPORT=5432;PP=18742;EP=18743
DOMAIN=pravoslavie-logos.ru;BASE=https://$DOMAIN
H=(curl -sS --max-time 15 --noproxy "$DOMAIN" --resolve "$DOMAIN:443:127.0.0.1")
test "$(id -u)" = 0
test "$(stat -c '%u:%a' "$B0")" = 0:700
test "$(git -C "$G" rev-parse "$D^{tree}")" = 53feb6b0ce0c44a7ed88e30cd2012db6c255563a
test "$(git -C "$G" rev-parse "$D^1")" = "$BACKEND"
W=$(mktemp -d /root/logos-l10-postflight.XXXXXX)
trap 'rm -rf -- "$W"' EXIT
git -C "$G" archive "$D" delivery/l10 | tar -x -C "$W"
PAYLOAD="$W/delivery/l10";B="$W/check";mkdir -m 700 "$B" "$B/config"
(cd "$PAYLOAD" && printf '%s  %s\n' 9ac809369d4d6eb7c20828228dd8fb87d830549fe9d84367191a9459c3db8425 deploy.sh b098b96b634b47502dbe0a68542a8892594023cb5fe4e43f61370084671d17c3 prepare.py ac040fee361cfbfed37dada048dec4ecf094dd1dbac6fc19f54bc20feb2f6ce6 manifest.json | sha256sum -c -)
python3 "$PAYLOAD/prepare.py" info --payload "$PAYLOAD" >/dev/null
(cd "$B0" && sha256sum -c SHA256SUMS >/dev/null && sha256sum -c rehearsal-proof.sha256 >/dev/null)
cmp -s "$B0/live.before" "$B0/live.after"
cmp -s "$B0/live.acl" "$B0/live.after.acl"
cmp -s "$B0/live.sequences" "$B0/live.after.sequences"
cmp -s "$B0/live.after.schema.added" "$PAYLOAD/schema-delta.jsonl"
test -f "$B0/live.after.schema.removed" && test ! -s "$B0/live.after.schema.removed"
test -f "$B0/static-postflight.log" && test ! -s "$B0/static-postflight.log"
test ! -e "$B0/service-env.json"
echo 'Historical backup, rehearsal, live DDL data/schema/ACL/sequence/static evidence: OK'
for u in "$PU" "$EU" nginx.service logos-pg-backup.timer;do systemctl is-active --quiet "$u";done
for mode in public editor;do
 u=logos-$mode.service
 test "$(systemctl show -p WorkingDirectory --value "$u")" = "$R/backend"
 cmp -s "$B0/$mode.next" "/etc/systemd/system/$u.d/90-l01-release.conf"
done
test "$(readlink -f "$CUR")" = "$U"
STATIC=$(readlink -f "$OLD/backend/static")
test "$(readlink -f "$R/backend/static")" = "$STATIC"
test "$(readlink -f "$R/backend/.venv")" = "$(readlink -f "$OLD/backend/.venv")"
# Verify archive source and both actual installed dist trees without reading
# editorial data, runtime env or secrets. Only report an aggregate.
python3 - "$G" "$BACKEND" "$R" "$PAYLOAD/manifest.json" <<'PY'
import hashlib,json,pathlib,subprocess,sys
repo,head,root,manifest=sys.argv[1:];root=pathlib.Path(root)
n=0
for raw in subprocess.check_output(['git','-C',repo,'ls-tree','-r','-z',head]).split(b'\0'):
 if not raw:continue
 meta,name=raw.split(b'\t',1);mode,kind,sha=meta.decode().split()
 assert kind=='blob' and mode in ('100644','100755')
 p=root/'backend'/name.decode()
 assert p.is_file() and not p.is_symlink()
 data=p.read_bytes()
 assert hashlib.sha1(f'blob {len(data)}\0'.encode()+data).hexdigest()==sha
 n+=1
m=json.load(open(manifest))
for rel,row in m['files'].items():
 p=root/rel
 assert p.is_file() and not p.is_symlink() and p.stat().st_size==row['size'] and hashlib.sha256(p.read_bytes()).hexdigest()==row['sha256']
print(f'Installed backend {n} tracked files and frontend {len(m["files"])} files byte-exact')
PY
ro(){ runuser -u postgres -- env PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=300000 -c work_mem=2MB -c max_parallel_workers_per_gather=0 -c timezone=UTC -c search_path=pg_catalog,public' "$PG/psql" -X -w -h "$SOCK" -p "$PGPORT" -v ON_ERROR_STOP=1 -At "$@"; }
test "$(ro -d "$DB" -c 'SELECT version_num FROM alembic_version')" = "$NEW_REVISION"
ro -d "$DB" -c 'SELECT path FROM editor_entry_settings WHERE id=1 AND version>=1 AND path IS NOT NULL' > "$B/entry"
ENTRY=$(cat "$B/entry");[[ $ENTRY =~ ^/[a-z0-9][a-z0-9-]{2,63}$ ]]
DRAFT_UID=$(ro -d "$DB" -c 'SELECT id FROM publications ORDER BY is_published,created_at DESC LIMIT 1')
[[ $DRAFT_UID =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]]
cp "$B0/articles.before" "$B0/public-routes.before" "$B/"
cp "$B0/config/unchanged.sha256" "$B/config/"
curlp(){ local path=$1;shift;printf 'url = "%s"\n' "$BASE$path" | "${H[@]}" --config - "$@" 2>/dev/null; }
http(){ local want=$1 path=$2 actual;shift 2;actual=$(curlp "$path" "$@" -o /dev/null -w '%{http_code}');if [[ $actual != "$want" ]];then echo "Postflight HTTP expected $want got $actual";return 1;fi; }
# Execute ONLY the original immutable HTTP/read-only tail, never its DDL,
# service activation or cleanup. Replace the single wrong route expectation.
python3 - "$PAYLOAD/deploy.sh" "$W/postflight.sh" <<'PY'
import pathlib,sys
s=pathlib.Path(sys.argv[1]).read_text()
a=s.index('wait_ready(){');b=s.index('# Credentials copied for migration',a)
tail=s[a:b]
old='for suffix in /categories /settings /collections /drafts;do http 200 "$ENTRY$suffix";done'
new='for suffix in /categories /settings /collections;do http 200 "$ENTRY$suffix";done\nhttp 404 "$ENTRY/drafts"\nhttp 200 "$ENTRY/drafts/$DRAFT_UID"\necho "Editor shell routes and bare-drafts 404: OK"'
assert tail.count(old)==1
tail=tail.replace(old,new)
for forbidden in ('cli migrate','systemctl stop','systemctl start','install -m','mv -Tf','pg_restore','pg_dump','dropdb','rm -f'):
 assert forbidden not in tail
tail=tail.replace('done < "$B/asset-urls"','done < "$B/asset-urls"\necho "Current and old immutable entry asset HTTP hashes: OK"')
tail=tail.replace('done < "$B/public-image-urls"','done < "$B/public-image-urls"\necho "Public article SSR/native images: OK"')
pathlib.Path(sys.argv[2]).write_text(tail)
PY
bash -n "$W/postflight.sh"
source "$W/postflight.sh"
echo "LOGOS_L10_POSTFLIGHT_OK BACKEND=$BACKEND FRONTEND=$FRONTEND DB=$NEW_REVISION BACKUP=$B0"
