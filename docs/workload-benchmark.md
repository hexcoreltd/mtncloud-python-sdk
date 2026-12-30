# Neobank account-read pilot

The first MTN/AWS comparison measures the latency of a single authenticated
account-list read from the same client location. At the workload revision below,
the handler queries PostgreSQL through Prisma and the production API rate limiter
uses Redis. The `/health` route only returns an application status document.
[Reference workload at the pinned revision](https://github.com/aoamusat/neobank-api/tree/17730a0ad35d60a3a2bcfa2dfa865a0feb4b9a50)

## Repeatable trial

1. Record the app commit, image digests, OS, CPU, RAM, disk class, deployment
   region, database placement, TLS termination and client location for each
   provider. Use revision `17730a0ad35d60a3a2bcfa2dfa865a0feb4b9a50` on both.
   Its Compose file specifies PostgreSQL 15 and Redis 7, and the app Dockerfile
   specifies Node.js 22. Use the same self-managed layout and digests, production
   mode, real Redis, and matching logging/telemetry settings.
2. Use the same synthetic dataset on each deployment. Give the benchmark user
   exactly one account and supply its application token through
   `NEOBANK_BENCHMARK_TOKEN`. Confirm the HTTPS origin belongs to the intended
   deployment and the admin can reach the VM from the approved network.
3. From the same external machine, run the command once per deployment, changing
   the origin and output filename. Record the start time and probe location.
   The runner uses one persistent HTTPS session with certificate verification,
   a direct connection and a fixed `GET /api/v1/accounts` path.

   ```bash
   uv run python tools/benchmark_accounts.py https://workload.example > provider-trials.jsonl
   ```

4. Each run warms up with 10 requests and measures three trials of 60 requests.
   One client starts requests at least one second apart. The production app's
   global rate limit at this revision is 100 requests per minute. The pilot
   reports achieved successful reads per second at that offered rate. Measuring
   saturation would require a separate experiment.
5. Retain each JSON line with the environment record. The outcome counts include
   HTTP failures, transport errors and responses with unexpected data. A failed
   phase exits 1 and stops subsequent phases. For successful responses,
   p50/p95/p99 use nearest ranks for end-to-end request latency including
   response validation. With 60 samples the trial p99 is its slowest successful
   read. Report the three trial values individually. Collect VM/DB resource
   metrics over the same UTC intervals if available.

## Evidence on 2026-12-15

| Experiment | Available evidence | Still needed |
| --- | --- | --- |
| Provisioning | The SDK roadmap records a disposable network, router and VM lifecycle on 2026-11-05. | Matched deployments, submit-to-running and submit-to-reachable times. |
| Networking | The diagnostic can compare observed router and interface references and report ingress evidence. | Current candidate-to-external-network mapping, effective rules and a successful external connection to the intended VM. |
| Application | The workload commit and bounded trial are reproducible. | Reachable, approved MTN and AWS deployments, a synthetic account per target and measured trials. |
| Recovery | The existing recovery runner's local checkpoint says `instance_created`. | Current inventory, console hash checkpoints and recovered data validation. |
| Cost | Historical POC terms are recorded in the handover. | Current billing authorization and comparable itemized charges. |
| Control plane | See the [bounded HTTP sample](control-plane-monitor.md#bounded-sample-on-2026-12-15). | A sustained external observer with known location and a concurrent workload probe. |

The SDK baseline for this preparation was `a2b2fe2eb80aeca7ea21db691bde9b0450978d47`
on a clean `main`. Before the changes, 1,563 offline tests passed and 55 guarded
tests skipped. Ruff, mypy and the wheel and source builds passed. Comparing MTN
with AWS requires current workloads and billing approval on both sides.
