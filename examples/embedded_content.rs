//! In-process Axum integration and benchmark driver. See docs/RETRIEVAL_BENCHMARKS.md.
use axum::{
    body::{to_bytes, Body},
    http::Request,
    Router,
};
use llm_memshare::{
    auth::AppState,
    db,
    model::{ListResponse, MemoryContent},
    router,
};
use std::{env, io, time::Instant};
use tower::ServiceExt;
use uuid::Uuid;

async fn read(app: &Router, token: &str, ids: &[Uuid]) -> anyhow::Result<Vec<MemoryContent>> {
    let req = Request::post("/v1/memories/batch-read?view=content")
        .header("authorization", format!("Bearer {token}"))
        .header("content-type", "application/json")
        .body(Body::from(serde_json::to_vec(
            &serde_json::json!({"ids":ids}),
        )?))?;
    let response = app.clone().oneshot(req).await?;
    anyhow::ensure!(
        response.status().is_success(),
        "batch failed with {}",
        response.status()
    );
    let body = to_bytes(response.into_body(), 32 * 1024 * 1024).await?;
    Ok(serde_json::from_slice::<ListResponse<MemoryContent>>(&body)?.items)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> anyhow::Result<()> {
    let batches: Vec<Vec<u64>> = serde_json::from_reader(io::stdin().lock())?;
    let token = env::var("BENCH_TOKEN")?;
    let pool = db::connect(&env::var("MEMSHARE_DATABASE_URL")?, 1).await?;
    db::verify_runtime_role(&pool).await?;
    let state = AppState::new(pool)
        .with_workspace_cache(
            env::var("MEMSHARE_CACHE_TENANT")?.parse()?,
            env::var("MEMSHARE_CACHE_WORKSPACE")?.parse()?,
            env::var("MEMSHARE_CACHE_MIB")?.parse()?,
        )
        .await?;
    let metrics = state.metrics.clone();
    let app = router(state);
    let mut results = Vec::new();
    for repeat in [false, true] {
        let mut samples = Vec::new();
        for (index, case) in batches.iter().enumerate() {
            let numbers = if repeat { &batches[0] } else { case };
            let ids: Vec<_> = numbers.iter().map(|&n| Uuid::from_u128(n.into())).collect();
            let start = Instant::now();
            let items = read(&app, &token, &ids).await?;
            let elapsed = start.elapsed().as_nanos();
            anyhow::ensure!(items.len() == numbers.len(), "incorrect item count");
            for ((row, &n), id) in items.iter().zip(numbers).zip(ids) {
                let kind = if n % 5 == 0 { "task_state" } else { "fact" };
                anyhow::ensure!(
                    row.id == id && row.kind == kind && row.content == format!("{n:x<128}"),
                    "incorrect batch result"
                );
            }
            if index >= 3 {
                samples.push(elapsed);
            }
        }
        results.push(samples);
    }
    let hits = format!("memshare_workspace_batch_hits_total {}", batches.len() * 2);
    anyhow::ensure!(
        metrics.render().lines().any(|l| l == hits),
        "unexpected cache miss"
    );
    serde_json::to_writer(io::stdout().lock(), &results)?;
    Ok(())
}
