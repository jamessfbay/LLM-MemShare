-- A hit only covers IDs already present in the snapshot. Inserts cannot
-- replace a cached PK without an UPDATE or DELETE. Never cache misses.
ALTER TABLE memshare.tenant_limits
    ADD COLUMN workspace_read_epoch uuid NOT NULL DEFAULT gen_random_uuid();

CREATE FUNCTION memshare.invalidate_workspace_reads() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
DECLARE changed uuid;
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        UPDATE memshare.tenant_limits SET workspace_read_epoch = gen_random_uuid();
    ELSE
        FOR changed IN SELECT DISTINCT tenant_id FROM prior_rows
                       WHERE scope = 'workspace' ORDER BY tenant_id
        LOOP
            UPDATE memshare.tenant_limits SET workspace_read_epoch = gen_random_uuid()
             WHERE tenant_id = changed;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'Missing tenant limits';
            END IF;
        END LOOP;
    END IF;
    RETURN NULL;
END
$$;

CREATE TRIGGER workspace_reads_update AFTER UPDATE ON memshare.memories
    REFERENCING OLD TABLE AS prior_rows FOR EACH STATEMENT
    EXECUTE FUNCTION memshare.invalidate_workspace_reads();
CREATE TRIGGER workspace_reads_delete AFTER DELETE ON memshare.memories
    REFERENCING OLD TABLE AS prior_rows FOR EACH STATEMENT
    EXECUTE FUNCTION memshare.invalidate_workspace_reads();
CREATE TRIGGER workspace_reads_truncate AFTER TRUNCATE ON memshare.memories
    FOR EACH STATEMENT EXECUTE FUNCTION memshare.invalidate_workspace_reads();

-- Called only after authenticate_request has consumed a rate-limit unit.
-- Run with the caller's RLS restrictions and commit the audit before delivery.
CREATE FUNCTION memshare.audit_workspace_batch(
    tid uuid, actor uuid, cred uuid, actor_kind text, ws uuid, epoch uuid, req text
) RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog AS $$
BEGIN
    PERFORM set_config('memshare.tenant_id',tid::text,true),
            set_config('memshare.principal_id',actor::text,true);
    INSERT INTO memshare.audit_events
        (tenant_id,id,actor_principal_id,credential_id,action,outcome,target_type,request_id)
    SELECT tid,gen_random_uuid(),actor,cred,'memory.batch_read','allowed','memory',req
      FROM memshare.tenant_limits l
      JOIN memshare.workspace_memberships wm ON wm.tenant_id=l.tenant_id
       AND wm.workspace_id=ws AND wm.principal_id=actor
     WHERE l.tenant_id=tid AND l.workspace_read_epoch=epoch AND wm.status='active'
       AND (actor_kind='user' OR EXISTS (
           SELECT FROM memshare.grants g
            WHERE g.tenant_id=tid AND g.subject_principal_id=actor AND g.workspace_id=ws
              AND g.scope='workspace' AND g.scope_id=ws AND 'read'=ANY(g.actions)
              AND g.revoked_at IS NULL AND (g.expires_at IS NULL OR g.expires_at>now())));
    RETURN FOUND;
END
$$;
