# 0002. LangFuse deployment

| | |
| :--- | :--- |
| **Status** | Accepted |
| **Date** | 2026-11-29 (proposed 2026-11-27) |
| **Deciders** | The project group |
| **Plan item** | P-02 |

## Context

Tracing to LangFuse is one of the four mandatory course requirements (TDD §1), and the evaluation protocol reads latency, token counts and scores from the traces. LangFuse can be self-hosted or used as a hosted service.

Facts checked on 2026-11-27, and the plan limits and region endpoints again on 2026-11-29:

- **Server and SDK versions are coupled when self-hosting.** LangFuse Python SDK v5, the current release, requires a self-hosted server of 4.59.0 or later. A v3 server works only with SDK v4. A v2 server has no OpenTelemetry endpoint at all (it was added in 3.22.0).
- **Self-hosting needs five containers** besides PostgreSQL: the web application, a worker, ClickHouse, Redis and S3-compatible storage (MinIO).
- **LangFuse Cloud's free Hobby plan** includes 50,000 units per month, 30 days of data access and **2 users**, and needs no credit card. The **Core plan** costs 29 USD per month, with 100,000 units, 90 days of data access and no user limit; further usage costs 8 USD per 100,000 units.
- **A unit** is one trace, one observation or one score.
- **Regions.** The EU region is `https://cloud.langfuse.com` (AWS, Ireland) and the US region is `https://us.cloud.langfuse.com`. Accounts and projects cannot be moved between regions.

Estimated usage: one audited claim produces roughly 20 observations (model calls, tool calls, workflow nodes) and 4 scores, so one 180-claim benchmark run is about 4,000 to 5,000 units. The evaluation protocol calls for up to 18 benchmark runs plus 120 injection runs, on top of four weeks of development traffic. That is well above 50,000 units in a month. This is an estimate made before any code exists and should be re-checked after the first real trace.

*Measured on 2026-12-05 (W1-04):* a cold one-claim audit with the real models (`openai/gpt-6-luna` for both tiers) was one trace of 31 observations, so 32 units: 12 per audit (13 through the API, which adds its span) and 19 for the claim, a verified claim whose retriever searched three times; no scores are sent. That puts a cold 180-claim benchmark pass at about 3,500 units, more where `revision_patcher` proposes patches (about 6 each), so about 4,000. The full system three times and the five controls once (8 passes) is about 32,000 units, which fits the Hobby quota only with little else in the month; three repetitions of every control (18 passes) is about 70,000 and does not. The conclusion above stands.

Other considerations:

- Thesis drafts are unpublished work. With self-hosting, their text never leaves the machine in a trace.
- The group has four members, so a two-user limit locks half of the group out of the traces.
- The final report links to representative traces. Links into a self-hosted instance only work on the machine that runs it.

## Options

### A. Self-host LangFuse v4

- No quota and no user limit; everything starts with `docker compose up`.
- Trace content stays local.
- Five extra containers. ClickHouse in particular needs memory, which may be a problem on a laptop that also runs PostgreSQL, Neo4j and RabbitMQ.
- Task W1-04 is real work, and the configuration must track LangFuse's own compose file.

### B. LangFuse Cloud, Hobby plan

- Nothing to run or maintain.
- Two users for a group of four.
- The estimated usage exceeds the monthly quota, and the plan has no paid overage.
- Trace content, including thesis text, is sent to a third party.

### C. LangFuse Cloud, Core plan

- Nothing to run; no user limit; shareable trace links.
- 29 USD for the month. Usage above 100,000 units is billed, and the estimate is close to that figure.
- Trace content is sent to a third party.

### D. Self-host LangFuse v3 with the SDK pinned to v4

- Works, and v3 is what most existing tutorials describe.
- Pins the project to a superseded SDK and server line from the first day.

## Decision

The group chose LangFuse Cloud. The proposal had recommended self-hosting (option A); the group preferred not to run and maintain five extra containers on every laptop.

1. **Use LangFuse Cloud in the EU region**, `https://cloud.langfuse.com`. No LangFuse service is part of the compose stack.
2. **Start on the Hobby plan (option B) and upgrade to Core (option C) when needed.** The upgrade is made when either of these happens:
   - the month's usage is on course to exceed 50,000 units before the planned runs are finished, or
   - more than two members need their own access to the LangFuse UI.
3. **One shared LangFuse project for the group.** Its public and secret key are passed to each member privately and live only in `.env`. They are never committed.
4. **The application only knows `LANGFUSE_HOST` and the two keys.** Moving to another region or to a self-hosted server later remains a configuration change.
5. **Tracing is optional at start-up.** When the keys are not set, the services start without tracing. CI and offline work therefore need no LangFuse account.
6. **The Python SDK is pinned to an exact version** in `uv.lock`. The cloud always runs the current server, so the server-side version coupling that applies to self-hosting does not arise.
7. **Traces used in the report are exported** as JSON or screenshots when they are produced, because the Hobby plan keeps data for 30 days only.
8. **Options A and D are not adopted.** A remains the fallback if the cloud becomes unsuitable (see the consequences on data); D is rejected for starting on a superseded version line.

## Consequences

- The compose stack loses five services (LangFuse web and worker, ClickHouse, Redis, MinIO), two volumes and the `langfuse` database. Laptops need less memory, and task W1-04 shrinks to creating the cloud project and sending a test trace.
- **Trace content leaves our machines.** Spans contain thesis sentences, retrieved paper excerpts and model outputs, and they are stored by LangFuse in the EU. The benchmark uses published papers and text written for the benchmark, so this is acceptable for the project. An unpublished thesis draft should be audited with tracing switched off, or only with its author's agreement.
- **The quota is a real constraint.** The estimate above says the full evaluation does not fit into 50,000 units. An upgrade to Core for the month of the benchmark runs (29 USD) should be expected and budgeted, unless measurement after the first real traces shows a much lower unit count per claim.
- **If the Hobby quota runs out mid-run**, traces for the rest of that run may be missing, and the evaluation protocol reads tokens and latency from traces. Check the usage page before each benchmark session, and do not start a run that the remaining quota cannot hold.
- **Two seats for four people** while on Hobby. The group decides who holds them; the others see traces through exports or screen sharing until the upgrade.
- **Thirty days of data access** on Hobby. Traces from week 1 are gone before the report is written, so anything worth keeping is exported when it is produced.
- Tracing and development need an internet connection. The worker already needs one for the model API.
- Trace links in the report work for readers who are given access to the project, which a self-hosted instance could not offer.

## Still to check

These were open when the decision was taken and are part of task W1-04:

- [x] Confirm the environment variable the pinned Python SDK reads for the endpoint. LangFuse's pages name both `LANGFUSE_HOST` and `LANGFUSE_BASE_URL`. *Done in W1-04:* `langfuse==5.3.0` reads `LANGFUSE_BASE_URL`, then its `host` argument, then `LANGFUSE_HOST` (deprecated), defaulting to `https://cloud.langfuse.com`. CiteGuard keeps `LANGFUSE_HOST` as its only endpoint variable and passes it explicitly as `base_url` (`backend/app/tracing.py`), so `LANGFUSE_BASE_URL` has no effect.
- [x] Send a test trace from a script and from inside a container, and confirm it appears in the EU project. *W1-04:* the script is `python -m app.tracing_check`. Without keys it exits 0 and sends nothing, on the host and in the backend image. From inside the image it reaches `https://cloud.langfuse.com`, which refused made-up keys with HTTP 401. Seeing the span in the project needs the project's keys. *Done on 2026-12-05:* with the project's keys, `python -m app.tracing_check` sent its span from the host and from inside `citeguard-backend:dev` (`docker run --rm --env-file .env …`), and the container's span was read back from the project through `GET /api/public/v2/observations` (LangFuse Cloud removed `GET /api/public/traces/{id}` on 2026-11-16). Without keys the image still exits 0 and sends nothing.
- [x] After the first real audit, count the units for one claim and redo the usage estimate above. *W3-02:* measured with scripted models: 52 units for a cold audit of the 3-claim sample chapter, 13 for a warm re-run; about 500 units for a cold 30-claim chapter and 100 for a warm one are estimated (TDD §10.2, "Units per audit"). The count with real models is still open. *Done on 2026-12-05 with real models:* 32 units for a cold one-claim audit, 12 per audit and 19 per verified claim; the estimate above is redone under "Estimated usage" and in TDD §10.2.
- [ ] Decide which two members hold the Hobby seats. *Still open:* a decision for the group, not a code task; the project works with one maintainer's keys until then.

## Changes made on acceptance

- TDD raised to baseline v1.3: the LangFuse services are removed from the compose file in §11.3, `LANGFUSE_HOST` defaults to the EU cloud endpoint, and §10.2 describes the deployment and the optional start-up check.
- README, `AGENTS.md` and the implementation plan (assumptions, W1-03, W1-04, risks) updated to match.
- Changelog entry added.

## Sources

- [LangFuse pricing](https://langfuse.com/pricing)
- [LangFuse Cloud data regions](https://langfuse.com/faq/all/cloud-data-regions)
- [LangFuse security and compliance](https://langfuse.com/security)
- [LangFuse versions and compatibility](https://langfuse.com/self-hosting/upgrade/versioning)
- [LangFuse SDK overview](https://langfuse.com/docs/observability/sdk/overview)
- [LangFuse OpenTelemetry integration](https://langfuse.com/integrations/native/opentelemetry)
- [LangFuse docs change stating the 4.59.0 minimum for Python SDK v5](https://github.com/langfuse/langfuse-docs/pull/4068)
