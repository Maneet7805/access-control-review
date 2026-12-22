"""What decides who may read or change what, so a seed can add data but cannot change the answer."""
import json

# One row per object, named in plain words. No object ids, so two builds of the same app compare equal.
ACCESS_QUERY = r"""
WITH ns AS (SELECT oid, nspname, nspowner, nspacl FROM pg_namespace
            WHERE nspname NOT LIKE 'pg\_%' AND nspname <> 'information_schema'),
rel AS (SELECT c.*, ns.nspname || '.' || c.relname AS full_name FROM pg_class c JOIN ns ON ns.oid = c.relnamespace)
SELECT json_object_agg(name, facts) FROM (
  SELECT CASE WHEN relkind IN ('v', 'm') THEN 'view ' WHEN relkind = 'S' THEN 'sequence ' ELSE 'table ' END
         || full_name AS name,
         json_build_object('row_security', relrowsecurity, 'row_security_forced', relforcerowsecurity,
           'owner', pg_get_userbyid(relowner), 'grants', relacl::text, 'options', reloptions,
           'definition', CASE WHEN relkind IN ('v', 'm') THEN pg_get_viewdef(oid) END) AS facts
    FROM rel WHERE relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
  UNION ALL
  SELECT 'column ' || r.full_name || '.' || a.attname,
         json_build_object('type', format_type(a.atttypid, a.atttypmod), 'not_null', a.attnotnull,
           'default', pg_get_expr(d.adbin, d.adrelid), 'grants', a.attacl::text)
    FROM pg_attribute a JOIN rel r ON r.oid = a.attrelid AND r.relkind IN ('r', 'p', 'v', 'm', 'f')
    LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attnum > 0 AND NOT a.attisdropped
  UNION ALL
  SELECT 'policy ' || policyname || ' on ' || schemaname || '.' || tablename, to_json(p) FROM pg_policies p
  UNION ALL
  SELECT 'function ' || nspname || '.' || proname || '(' || pg_get_function_identity_arguments(p.oid) || ')',
         json_build_object('definition', pg_get_functiondef(p.oid), 'owner', pg_get_userbyid(proowner),
           'grants', proacl::text)
    FROM pg_proc p JOIN ns ON ns.oid = p.pronamespace WHERE p.prokind <> 'a'
  UNION ALL
  SELECT 'schema ' || nspname, json_build_object('owner', pg_get_userbyid(nspowner), 'grants', nspacl::text) FROM ns
  UNION ALL
  SELECT 'role ' || rolname, (to_jsonb(r) - 'oid' - 'rolpassword')::json FROM pg_roles r
  UNION ALL
  SELECT 'member ' || pg_get_userbyid(member) || ' of ' || pg_get_userbyid(roleid),
         json_build_object('admin', bool_or(admin_option))
    FROM pg_auth_members GROUP BY member, roleid
  UNION ALL
  SELECT 'settings of role ' || coalesce(r.rolname, '(all)') || ' in database ' || coalesce(d.datname, '(all)'),
         to_json(s.setconfig)
    FROM pg_db_role_setting s LEFT JOIN pg_roles r ON r.oid = s.setrole
    LEFT JOIN pg_database d ON d.oid = s.setdatabase
  UNION ALL
  SELECT 'constraint ' || conname || ' on ' || r.full_name, to_json(pg_get_constraintdef(c.oid))
    FROM pg_constraint c JOIN rel r ON r.oid = c.conrelid
  UNION ALL
  SELECT 'index ' || i.relname || ' on ' || r.full_name, to_json(pg_get_indexdef(i.oid))
    FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid JOIN rel r ON r.oid = x.indrelid WHERE x.indisunique
  UNION ALL
  SELECT 'trigger ' || t.tgname || ' on ' || r.full_name,
         json_build_object('definition', pg_get_triggerdef(t.oid), 'enabled', t.tgenabled)
    FROM pg_trigger t JOIN rel r ON r.oid = t.tgrelid WHERE NOT t.tgisinternal
  UNION ALL
  SELECT 'rule ' || rulename || ' on ' || schemaname || '.' || tablename, to_json(definition) FROM pg_rules
) facts
"""


def access_state(box):
    return json.loads(box.run(ACCESS_QUERY))


def changes(before, after):
    """The names of what differs, one for each changed field."""
    found = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        if isinstance(old, dict) and isinstance(new, dict):
            found += [f"{name} ({field})" for field in sorted(old.keys() | new.keys())
                      if old.get(field) != new.get(field)]
        else:
            found.append(name)
    return found
