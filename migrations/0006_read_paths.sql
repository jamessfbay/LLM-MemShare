-- Tenant-wide pages have no workspace equality constraint. Match both sort
-- columns so PostgreSQL can stop after the last authorized row on a page.
CREATE INDEX memories_tenant_page_idx ON memshare.memories
    (tenant_id, updated_at DESC, id DESC) WHERE deleted_at IS NULL;

-- The status-specific inbox index cannot deliver a mixed-status page in order.
CREATE INDEX handoffs_target_page_idx ON memshare.handoffs
    (tenant_id, target_agent_id, created_at DESC, id DESC);
CREATE INDEX handoffs_source_page_idx ON memshare.handoffs
    (tenant_id, source_agent_id, created_at DESC, id DESC);

-- Authentication prunes expired windows across all credentials in the tenant.
CREATE INDEX request_counters_expiry_idx ON memshare.request_counters
    (tenant_id, window_start);
