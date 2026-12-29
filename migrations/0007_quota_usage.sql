-- SQLx runs this migration in one transaction. Block writers across the
-- backfill and trigger installation so a change cannot be missed or counted twice.
LOCK TABLE memshare.tenant_limits, memshare.principals, memshare.memories,
    memshare.handoffs IN ACCESS EXCLUSIVE MODE;
ALTER TABLE memshare.tenant_limits
    ADD COLUMN used_principals bigint NOT NULL DEFAULT 0 CHECK (used_principals >= 0),
    ADD COLUMN used_memories bigint NOT NULL DEFAULT 0 CHECK (used_memories >= 0),
    ADD COLUMN used_handoffs bigint NOT NULL DEFAULT 0 CHECK (used_handoffs >= 0);

ALTER TABLE memshare.memories NO FORCE ROW LEVEL SECURITY;
ALTER TABLE memshare.handoffs NO FORCE ROW LEVEL SECURITY;

UPDATE memshare.tenant_limits l SET used_principals = c.n
FROM (SELECT tenant_id, count(*) AS n FROM memshare.principals GROUP BY tenant_id) c
WHERE l.tenant_id = c.tenant_id;
UPDATE memshare.tenant_limits l SET used_memories = c.n
FROM (SELECT tenant_id, count(*) AS n FROM memshare.memories
      WHERE deleted_at IS NULL GROUP BY tenant_id) c
WHERE l.tenant_id = c.tenant_id;
UPDATE memshare.tenant_limits l SET used_handoffs = c.n
FROM (SELECT tenant_id, count(*) AS n FROM memshare.handoffs
      WHERE status IN ('queued','claimed') GROUP BY tenant_id) c
WHERE l.tenant_id = c.tenant_id;

ALTER TABLE memshare.memories FORCE ROW LEVEL SECURITY;
ALTER TABLE memshare.handoffs FORCE ROW LEVEL SECURITY;

-- Generate static SQL once at migration time. Transition tables let a bulk
-- import update each tenant once. A status change with zero net usage (e.g.
-- queued -> claimed) never locks the limits row. Lock tenants in UUID order.
DO $migration$
DECLARE
    resource text;
    predicate text;
    operation text;
    changes text;
    refs text;
    fn text;
BEGIN
    FOR resource, predicate IN VALUES
        ('principals', 'true'),
        ('memories', 'deleted_at IS NULL'),
        ('handoffs', 'status IN (''queued'',''claimed'')')
    LOOP
        FOREACH operation IN ARRAY ARRAY['INSERT','UPDATE','DELETE'] LOOP
            fn := 'quota_' || resource || '_' || lower(operation);
            refs := concat_ws(' ',
                CASE WHEN operation <> 'INSERT' THEN 'OLD TABLE AS prior_rows' END,
                CASE WHEN operation <> 'DELETE' THEN 'NEW TABLE AS next_rows' END);
            changes := concat_ws(' UNION ALL ',
                CASE WHEN operation <> 'INSERT' THEN
                    'SELECT tenant_id, -1 AS delta FROM prior_rows WHERE ' || predicate END,
                CASE WHEN operation <> 'DELETE' THEN
                    'SELECT tenant_id, 1 AS delta FROM next_rows WHERE ' || predicate END);
            EXECUTE format($ddl$
                CREATE FUNCTION memshare.%1$I() RETURNS trigger
                LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $body$
                DECLARE change record;
                BEGIN
                    FOR change IN
                        SELECT tenant_id, sum(delta) AS amount FROM (%2$s) AS changes
                        GROUP BY tenant_id HAVING sum(delta) <> 0 ORDER BY tenant_id
                    LOOP
                        UPDATE memshare.tenant_limits SET %3$I = %3$I + change.amount
                        WHERE tenant_id = change.tenant_id;
                        IF NOT FOUND THEN
                            RAISE EXCEPTION 'Missing tenant limits';
                        END IF;
                    END LOOP;
                    RETURN NULL;
                END
                $body$
            $ddl$, fn, changes, 'used_' || resource);
            EXECUTE format(
                'CREATE TRIGGER %1$I AFTER %2$s ON memshare.%3$I REFERENCING %4$s
                 FOR EACH STATEMENT EXECUTE FUNCTION memshare.%1$I()',
                fn, operation, resource, refs);
        END LOOP;
    END LOOP;
END
$migration$;
