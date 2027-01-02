# Sourced only after exact delivery tree validation. Functions use protected
# output files and the existing read-only PostgreSQL command.
# Compare the old columns of *every* existing table, including private
# materials, without printing rows or their individual content hashes.
freeze_old_layout(){
 ro -d "$1" -c "SELECT c.relname||'|'||string_agg(a.attname,',' ORDER BY a.attnum) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid WHERE n.nspname='public' AND c.relkind IN ('r','p') AND c.relname<>'alembic_version' AND a.attnum>0 AND NOT a.attisdropped GROUP BY c.relname ORDER BY c.relname" > "$B/old-columns"
 ro -d "$1" -c "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='S' ORDER BY c.relname" > "$B/old-sequences"
 test -s "$B/old-columns"
}
snapshot(){
 local db=$1 output=$2 table cols col quoted sep
 local -a names
 : > "$output"
 while IFS='|' read -r table cols;do
  [[ $table =~ ^[a-z][a-z0-9_]*$ && $cols =~ ^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$ ]]
  IFS=',' read -ra names <<< "$cols";quoted=;sep=
  for col in "${names[@]}";do quoted+="$sep\"$col\"";sep=,;done
  printf '%s ' "$table" >> "$output"
  ro -d "$db" -c "SELECT encode(sha256(convert_to(to_jsonb(t)::text,'UTF8')),'hex') FROM (SELECT $quoted FROM public.\"$table\") AS t ORDER BY to_jsonb(t)::text" | sha256sum | cut -d' ' -f1 >> "$output"
 done < "$B/old-columns"
 test -s "$output"
}
snapshot_sequences(){
 local db=$1 output=$2 seq
 : > "$output"
 while IFS= read -r seq;do
  [[ $seq =~ ^[a-z][a-z0-9_]*$ ]]
  printf '%s ' "$seq" >> "$output"
  ro -d "$db" -c "SELECT last_value||'|'||is_called FROM public.\"$seq\"" >> "$output"
 done < "$B/old-sequences"
}
# Existing object ownership and effective ACL entries must remain exact.
# Keep role metadata private, independent from environment/fixture-specific
# names in the additive schema contract.
snapshot_acl(){
 local db=$1 output=$2 all="${2}.all"
 ro -d "$db" -c "
 SELECT jsonb_build_array(c.relname,c.relkind,pg_get_userbyid(c.relowner),a.grantor::regrole::text,a.grantee::regrole::text,a.privilege_type,a.is_grantable)::text
 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
 LEFT JOIN LATERAL aclexplode(COALESCE(c.relacl,acldefault(CASE WHEN c.relkind='S' THEN 'S'::\"char\" ELSE 'r'::\"char\" END,c.relowner))) a ON true
 WHERE n.nspname='public' AND c.relkind IN ('r','p','S')
 " > "$all"
 python3 - "$B/old-columns" "$B/old-sequences" "$all" <<'PYACL' | LC_ALL=C sort > "$output"
import json,sys
names={line.split('|',1)[0].strip() for line in open(sys.argv[1])}|{line.strip() for line in open(sys.argv[2])}|{'alembic_version'}
for line in open(sys.argv[3]):
 row=json.loads(line)
 if row[0] in names:print(json.dumps(row,ensure_ascii=False))
PYACL
 test -s "$output"
}
# PostgreSQL 14 dump/restore reparses a varchar constant-array cast as
# separate element casts to text. Canonicalize ONLY that proven equivalent
# representation for CHECK constraints; never drop/round other expressions.
normalize_schema(){
 python3 -c '
import json,re,sys
item=r"\x27[A-Za-z0-9_./-]+\x27::character varying"
array=re.compile(r"\(\(ARRAY\[("+item+r"(?:, "+item+r")*)\]\)::text\[\]\)")
for line in sys.stdin:
 row=json.loads(line)
 if row[0]=="constraint" and row[3]=="c":
  row[4]=array.sub(lambda m:"(ARRAY["+ ", ".join("("+v+")::text" for v in m.group(1).split(", "))+"])" ,row[4])
 print(json.dumps(row,ensure_ascii=False))
'
}
# Exact additive schema contract: existing table/column/constraint/index/
# sequence definitions cannot vanish or change; every new definition must
# match the synthetic PG14 migration on the final pinned source.
schema_snapshot(){
 ro -d "$1" -c "
 WITH t AS (SELECT c.* FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p')),
 s AS (SELECT c.* FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='S')
 SELECT jsonb_build_array('table',relname,relkind,relrowsecurity,relforcerowsecurity,relpersistence)::text FROM t
 UNION ALL SELECT jsonb_build_array('column',t.relname,a.attname,a.attnum,format_type(a.atttypid,a.atttypmod),a.attnotnull,a.attidentity,a.attgenerated,pg_get_expr(d.adbin,d.adrelid),a.attcollation::regcollation::text)::text FROM t JOIN pg_attribute a ON a.attrelid=t.oid LEFT JOIN pg_attrdef d ON d.adrelid=t.oid AND d.adnum=a.attnum WHERE a.attnum>0 AND NOT a.attisdropped
 UNION ALL SELECT jsonb_build_array('constraint',t.relname,c.conname,c.contype,pg_get_constraintdef(c.oid,false),c.convalidated,c.condeferrable,c.condeferred)::text FROM t JOIN pg_constraint c ON c.conrelid=t.oid
 UNION ALL SELECT jsonb_build_array('index',t.relname,j.relname,pg_get_indexdef(i.indexrelid),i.indisvalid,i.indisready,i.indisunique,i.indisprimary)::text FROM t JOIN pg_index i ON i.indrelid=t.oid JOIN pg_class j ON j.oid=i.indexrelid
 UNION ALL SELECT jsonb_build_array('trigger',t.relname,g.tgname,pg_get_triggerdef(g.oid,false),g.tgenabled)::text FROM t JOIN pg_trigger g ON g.tgrelid=t.oid WHERE NOT g.tgisinternal
 UNION ALL SELECT jsonb_build_array('policy',t.relname,p.polname,p.polcmd,p.polpermissive,p.polroles::regrole[]::text,pg_get_expr(p.polqual,p.polrelid),pg_get_expr(p.polwithcheck,p.polrelid))::text FROM t JOIN pg_policy p ON p.polrelid=t.oid
 UNION ALL SELECT jsonb_build_array('sequence',s.relname,format_type(q.seqtypid,NULL),q.seqstart,q.seqincrement,q.seqmax,q.seqmin,q.seqcache,q.seqcycle)::text FROM s JOIN pg_sequence q ON q.seqrelid=s.oid
 " | normalize_schema | LC_ALL=C sort > "$2"
 test -s "$2"
}
verify_additive_schema(){
 local db=$1 label=$2
 schema_snapshot "$db" "$B/$label.schema" || return 1
 LC_ALL=C comm -23 "$B/live.schema" "$B/$label.schema" > "$B/$label.schema.removed" || return 1
 test ! -s "$B/$label.schema.removed" || return 1
 LC_ALL=C comm -13 "$B/live.schema" "$B/$label.schema" > "$B/$label.schema.added" || return 1
 cmp -s "$B/$label.schema.added" "$PAYLOAD/schema-delta.jsonl"
}
verify_new_state(){
 local db=$1 table
 test "$(ro -d "$db" -c 'SELECT version_num FROM alembic_version')" = "$NEW_REVISION" || return 1
 # Only existing planned shared defaults; no new user content, no grants.
 while IFS= read -r table;do
  [[ $table =~ ^[a-z][a-z0-9_]*$ ]] || return 1
  test "$(ro -d "$db" -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname='$table' AND c.relowner=(SELECT datdba FROM pg_database WHERE datname=current_database()) AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) a WHERE a.grantee<>c.relowner)")" = 1 || return 1
  case "$table" in
   research_directions|research_direction_revisions) continue;;
  esac
  test "$(ro -d "$db" -c "SELECT count(*) FROM public.\"$table\"")" = 0 || return 1
 done < "$PAYLOAD/new-tables.txt"
 test "$(ro -d "$db" -c "SELECT count(*) FROM research_directions")" = 4 || return 1
 test "$(ro -d "$db" -c "SELECT count(*) FROM research_direction_revisions")" = 4 || return 1
 test "$(ro -d "$db" -c "SELECT count(*) FROM research_directions d JOIN research_direction_revisions r ON r.direction_id=d.id AND r.version=1 WHERE d.owner_uid IS NULL AND d.status='active' AND d.version=1 AND d.creation_hash IS NULL AND d.description='' AND r.actor_uid IS NULL AND r.snapshot->>'name'=d.name AND r.snapshot->>'id'=d.id::text AND r.snapshot->>'is_default'='true' AND (r.snapshot->>'version')::integer=1 AND r.snapshot->>'status'='active' AND r.snapshot->>'description'='' AND (d.id::text,d.name) IN (('00000000-0000-0000-0000-000000000101','Нравственное богословие'),('00000000-0000-0000-0000-000000000102','Догматическое богословие'),('00000000-0000-0000-0000-000000000103','Сравнительное богословие и религиоведение'),('00000000-0000-0000-0000-000000000104','Философская критика'))")" = 4 || return 1
 test "$(ro -d "$db" -c "SELECT count(*) FROM researches WHERE links_version<>0 OR methodology_version<>0")" = 0 || return 1
 test "$(ro -d "$db" -c "SELECT count(*) FROM editorial_sources WHERE scope<>'shared' OR owner_uid IS NOT NULL")" = 0 || return 1
 test "$(ro -d "$db" -c "SELECT count(*) FROM media_assets WHERE scope<>'article_editor' OR owner_uid IS NOT NULL")" = 0 || return 1
 # Exact new sequence ACLs, using only names from the sealed schema contract.
 local seq seqs
 seqs=$(python3 -c 'import json,sys; [print(r[1]) for r in map(json.loads,open(sys.argv[1])) if r[0]=="sequence"]' "$PAYLOAD/schema-delta.jsonl") || return 1
 while IFS= read -r seq;do
  [[ -n $seq ]] || continue
  [[ $seq =~ ^[a-z][a-z0-9_]*$ ]] || return 1
  test "$(ro -d "$db" -c "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relname='$seq' AND c.relkind='S' AND c.relowner=(SELECT datdba FROM pg_database WHERE datname=current_database()) AND NOT EXISTS(SELECT 1 FROM aclexplode(COALESCE(c.relacl,acldefault('S',c.relowner))) a WHERE a.grantee<>c.relowner)")" = 1 || return 1
 done <<< "$seqs"
}
