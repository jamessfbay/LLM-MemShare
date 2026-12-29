//! Rust SDK driver for scripts/benchmark-blocks.py. Input includes warm-ups.
use llm_memshare::MemShareClient;
use std::{env, io, time::Instant};
use uuid::Uuid;

#[tokio::main(flavor = "current_thread")]
async fn main() -> anyhow::Result<()> {
    let batches: Vec<Vec<u64>> = serde_json::from_reader(io::stdin().lock())?;
    let client = MemShareClient::new(&env::var("BENCH_ENDPOINT")?, env::var("BENCH_TOKEN")?)?;
    let mut results = Vec::new();
    for repeat in [false, true] {
        let mut samples = Vec::new();
        for (index, case) in batches.iter().enumerate() {
            let numbers = if repeat { &batches[0] } else { case };
            let ids: Vec<_> = numbers.iter().map(|&n| Uuid::from_u128(n.into())).collect();
            let start = Instant::now();
            let items = client.batch_read_content(&ids).await?.items;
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
    serde_json::to_writer(io::stdout().lock(), &results)?;
    Ok(())
}
