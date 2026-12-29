-- Match both equality predicates and the complete keyset order. Keep the
-- tenant-wide index for pages that mix kinds.
CREATE INDEX memories_kind_page_idx ON memshare.memories
    (tenant_id, kind, updated_at DESC, id DESC) WHERE deleted_at IS NULL;
