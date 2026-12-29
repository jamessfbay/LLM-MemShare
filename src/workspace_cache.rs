//! Positive-only compact workspace snapshots. PostgreSQL validates every hit.
use crate::{
    error::{AppError, AppResult},
    model::MemoryContent,
};
use futures_util::TryStreamExt;
use sqlx::PgPool;
use std::{
    collections::HashMap,
    sync::{Arc, RwLock},
    time::Duration,
};
use uuid::Uuid;

#[derive(Default)]
struct Snapshot {
    epoch: Uuid,
    usage: i64,
    rows: HashMap<Uuid, Box<[u8]>>,
}

pub(crate) struct WorkspaceCache {
    tenant: Uuid,
    workspace: Uuid,
    budget: usize,
    snapshot: RwLock<Arc<Snapshot>>,
}

impl WorkspaceCache {
    pub async fn start(
        pool: &PgPool,
        tenant: Uuid,
        workspace: Uuid,
        mib: usize,
    ) -> AppResult<Arc<Self>> {
        if !(1..=2048).contains(&mib) {
            return Err(AppError::config("Workspace cache size must be 1-2048 MiB"));
        }
        let ready: bool = sqlx::query_scalar(
            "SELECT count(*)=3 FROM pg_catalog.pg_trigger
             WHERE tgrelid='memshare.memories'::regclass AND tgenabled IN ('O','A')
             AND tgname IN ('workspace_reads_update','workspace_reads_delete','workspace_reads_truncate')",
        )
        .fetch_one(pool)
        .await?;
        if !ready {
            return Err(AppError::config(
                "Workspace cache requires migration 0009 and enabled invalidation triggers",
            ));
        }
        let cache = Arc::new(Self {
            tenant,
            workspace,
            budget: mib * 1024 * 1024,
            snapshot: RwLock::default(),
        });
        cache.refresh(pool).await?;
        let weak = Arc::downgrade(&cache);
        let pool = pool.clone();
        tokio::spawn(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(30)).await;
                let Some(cache) = weak.upgrade() else { break };
                if pool.is_closed() {
                    break;
                }
                if let Err(error) = cache.refresh(&pool).await {
                    tracing::warn!(%error, "workspace refresh failed");
                }
            }
        });
        Ok(cache)
    }

    async fn refresh(&self, pool: &PgPool) -> AppResult<()> {
        let mut tx = pool.begin().await?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            .execute(&mut *tx)
            .await?;
        sqlx::query("SELECT set_config('memshare.tenant_id',$1,true)")
            .bind(self.tenant.to_string())
            .execute(&mut *tx)
            .await?;
        let (epoch, usage): (Uuid, i64) = sqlx::query_as(
            "SELECT l.workspace_read_epoch,l.used_memories FROM memshare.tenant_limits l
             JOIN memshare.workspaces w USING (tenant_id) WHERE l.tenant_id=$1 AND w.id=$2",
        )
        .bind(self.tenant)
        .bind(self.workspace)
        .fetch_optional(&mut *tx)
        .await?
        .ok_or_else(|| AppError::config("Unknown cache tenant or workspace"))?;
        let unchanged = {
            let current = self.snapshot.read().unwrap();
            current.epoch == epoch && current.usage == usage
        };
        if unchanged {
            tx.commit().await?;
            return Ok(());
        }
        let mut rows = HashMap::new();
        let mut remaining = self.budget;
        {
            let mut stream = sqlx::query_as::<_, MemoryContent>(
                "SELECT id,kind,content FROM memshare.memories WHERE tenant_id=$1
                 AND workspace_id=$2 AND scope='workspace' AND scope_id=$2
                 AND deleted_at IS NULL AND expires_at IS NULL ORDER BY id LIMIT 1000000",
            )
            .bind(self.tenant)
            .bind(self.workspace)
            .fetch(&mut *tx);
            while let Some(row) = stream.try_next().await? {
                let data = serde_json::to_vec(&row).expect("serializable memory content");
                // Account for the key, hash table slack and per-value allocation.
                let Some(next) = remaining.checked_sub(data.len() + 96) else {
                    break;
                };
                remaining = next;
                rows.insert(row.id, data.into_boxed_slice());
            }
        }
        tx.commit().await?;
        tracing::info!(rows = rows.len(), "loaded workspace content");
        *self.snapshot.write().unwrap() = Arc::new(Snapshot { epoch, usage, rows });
        Ok(())
    }

    pub async fn candidate(
        &self,
        request: &mut axum::extract::Request,
    ) -> AppResult<Option<Candidate>> {
        use axum::body::{Body, HttpBody};
        use axum::http::{header::CONTENT_TYPE, Method};
        if request.method() != Method::POST
            || request.uri().path() != "/v1/memories/batch-read"
            || request.uri().query() != Some("view=content")
            || request
                .headers()
                .get(CONTENT_TYPE)
                .is_none_or(|v| v != "application/json")
            || request.body().size_hint().upper().unwrap_or(u64::MAX) > 8192
        {
            return Ok(None);
        }
        let body = std::mem::replace(request.body_mut(), Body::empty());
        let bytes = axum::body::to_bytes(body, 8192)
            .await
            .map_err(|_| AppError::invalid("Invalid batch body"))?;
        let parsed = serde_json::from_slice::<crate::model::BatchReadRequest>(&bytes);
        *request.body_mut() = Body::from(bytes);
        let Ok(crate::model::BatchReadRequest { ids }) = parsed else {
            return Ok(None);
        };
        if !crate::api::valid_batch_ids(&ids) {
            return Ok(None);
        }
        let snapshot = self.snapshot.read().unwrap().clone();
        Ok(ids
            .iter()
            .all(|id| snapshot.rows.contains_key(id))
            .then_some(Candidate {
                snapshot,
                ids,
                tenant: self.tenant,
                workspace: self.workspace,
            }))
    }
}

pub(crate) struct Candidate {
    snapshot: Arc<Snapshot>,
    ids: Vec<Uuid>,
    pub tenant: Uuid,
    pub workspace: Uuid,
}

impl Candidate {
    pub fn epoch(&self) -> Uuid {
        self.snapshot.epoch
    }

    pub fn into_json(self) -> Vec<u8> {
        let records: Vec<_> = self.ids.iter().map(|id| &self.snapshot.rows[id]).collect();
        let mut body = Vec::with_capacity(12 + records.iter().map(|r| r.len() + 1).sum::<usize>());
        body.extend_from_slice(br#"{"items":["#);
        for (i, record) in records.iter().enumerate() {
            if i > 0 {
                body.push(b',');
            }
            body.extend_from_slice(record);
        }
        body.extend_from_slice(b"]}");
        body
    }
}
