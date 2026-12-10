# Manimator V2

Natural language to verified **Manim Community v0.19** mathematical animations, engineered to run at **\$0/month** across four scale-to-zero services: **Vercel (Next.js)**, **Modal (Slim Ingress + Orchestrator + Network-Blocked Sandbox)**, **Supabase (Postgres + FORCE RLS + Storage)**, and **Langfuse (Observability)**.

---

## Architecture

```mermaid
flowchart LR
  User["Browser / MCP Client"] -->|"POST /api/render (Browser opt X-Gemini-API-Key)"| WebAPI["Vercel Next.js API"]
  WebAPI -->|"1. Canonicalize + Cache Lookup + Atomic Rate-Limit RPC"| DB["Supabase Postgres (FORCE RLS)"]
  WebAPI -->|"2. HMAC-signed dispatch + RSA-OAEP sealed BYOK"| Ingress["Modal Slim Ingress (<2s cold start)"]
  Ingress -->|"3. Spawn async worker"| Orch["Modal Orchestrator (Holds Secrets)"]
  Orch -->|"4. Atomic CAS claim (QUEUED -> PLAN)"| DB
  Orch -->|"5. PLAN / CODE / VISUAL_QA / FIX"| Gemini["Gemini API (google-genai)"]
  Orch -->|"6. Untrusted .py only (NO secrets)"| Sbx["Modal Sandbox (manimuser, block_network=True)"]
  Sbx -->|".mp4 + 3 PNG keyframes + 8KB stderr"| Orch
  Orch -->|"7. Finalize: upload verified .mp4 + keyframes + cache upsert"| Store["Supabase Storage (immutable)"]
  Orch -->|"8. Scrubbed traces + flush()"| LF["Langfuse"]
  User -->|"Poll GET /api/jobs/:id"| WebAPI
```

### Explicit Agent State Machine
`QUEUED` → `PLAN` → `GENERATE_CODE` → `AST_STATIC_VALIDATE` → `SANDBOX_RENDER_DRAFT` (`-ql` 480p15) → `VISUAL_QA_CRITIC` (`25% / 60% / 95%` keyframes) → `FIX_ERROR` → `FINAL_RENDER_UPLOAD` (`-qm` 720p30) → `COMPLETE` | `FAILED`

---

## Baseline-and-Delta Benchmarks (Live Modal + Gemini Runs)

Scored under one unified judge (`exit_code == 0` + deterministic blank/frozen pixel pre-check + Gemini Vision Visual QA rubric) across a stratified 5-prompt slice (`easy_01`, `med_01`, `med_02`, `hard_01`, `hard_04` from the 20-prompt dataset in [`evals/prompts.json`](evals/prompts.json)):

| Variant | N | Compile Pass (%) | Visual Pass (%) | Delta vs V1-Legacy | VQA Catch & Fix (%) | p50 Latency (s) | p95 Latency (s) | Avg Cost / Pass (¢) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `v1_legacy` (frozen V1 prompt, single-shot) | 5 | 80.0% | 20.0% | — | 0.0% | 17.2s | 29.0s | 0.04¢ |
| `v1_clean` (ManimCE v0.19 cheat sheet, 0 retries) | 5 | 100.0% | 60.0% | +40.0% | 0.0% | 70.3s | 79.7s | 0.09¢ |
| `v2_agentic` (AST + state machine + Visual QA + retries) | 5 | 80.0% | **80.0%** | **+60.0%** | **20.0%** | 170.6s | 234.2s | **0.34¢** |

*Reproduce this 5-prompt slice via `python evals/run_evals.py --ids easy_01,med_01,med_02,hard_01,hard_04` or expand to all 20 prompts with checkpointing via `python evals/run_evals.py`.*

---

## Failure Modes & Guardrails

| Failure Mode | Real Cause Observed | Guardrail Implemented |
| :--- | :--- | :--- |
| **Compiled, visuals broken** | V1 exited `code 0` on 80% of prompts while only 20% passed Visual QA (blank final frames, overlapping labels). | Two-pass `-ql` draft → deterministic `$0` blank/frozen pixel pre-check → Gemini Vision 3-keyframe critic → `FIX_ERROR` loop + unconditional best-working-code ratchet. |
| **Untrusted code / TeX file reads** | V1 mounted `PROJECT_ROOT` `rw` exposing `.env`; TeX `\input{/etc/passwd}` and Manim `Code`/`SVGMobject` read host/container files. | `<10ms` AST static validator + real isolation inside `modal.Sandbox(block_network=True, secrets=[])` running as unprivileged `manimuser` with hardened `texmf.cnf` (`shell_escape = f`, `openin_any = p`), `O_NOFOLLOW` artifact copy, and `ffprobe` verification. |
| **Deprecated ManimGL & dead models** | LLMs hallucinate `ShowCreation`, `TextMobject`, `MathTex("r'...'")`; `gemini-2.5-pro` returned `404 NOT_FOUND` on new keys. | Compact ManimCE v0.19 cheat sheet, AST deprecation flags, env-configurable live fallback chains (`GEMINI_FAST_MODELS`, `GEMINI_CODE_MODELS`) falling back on 404/429/5xx. |
| **BYOK key leakage** | Plaintext API keys passed to job queues or SDK loggers leak into control planes, error traces, or observability dashboards. | Browser `sessionStorage` only (cleared on tab close), RSA-OAEP-SHA256 job-bound 600s sealed envelopes from Vercel → Modal, `ContextVar` secret registry + root `logging.setLogRecordFactory` + `LangfuseTraceSink` scrubbing + static `SafeErrorCode` enums. |
| **Abuse & free-tier exhaustion** | Uncapped concurrent renders, IPv6 `/64` rotation, or oversized MP4s can drain Modal/Supabase free tiers. | Atomic Postgres `enqueue_job_with_rate_limit` RPC (`pg_advisory_xact_lock`, IPv4 `/32` + IPv6 `/64` HMAC hashing, isolated hosted 5/hr & 50/day vs BYOK 30/hr & 100/day caps, max 5 concurrent jobs), 12 MB MP4 cap, and `$0.00` prompt-hash caching. |

---

## Repository Layout

- [`contracts/job-contract.json`](contracts/job-contract.json) — Single source of truth for `JobState`, `DefectType`, and `SafeErrorCode` shared by Python, TypeScript, and SQL.
- [`backend/manimator/`](backend/manimator/) — AST validator, canonical hashing, RSA-OAEP BYOK sealing & log scrubbing, stage-agnostic `LLMRouter`, `JobStore`, hardened `ModalSandboxRunner`, deterministic pixel pre-check, `LangfuseTraceSink`, `RenderPipeline`, and `modal_app.py`.
- [`supabase/migrations/0001_init.sql`](supabase/migrations/0001_init.sql) — Idempotent Postgres 17 schema, `FORCE ROW LEVEL SECURITY`, locked-down `service_role`-only RPCs, and Storage bucket config.
- [`web/`](web/) — Next.js App Router UI and API routes (`/api/render`, `/api/jobs/[id]`, `/api/presets`).
- [`evals/`](evals/) — 20-prompt tiered dataset and 3-row unified-judge benchmark runner.
- [`mcp/`](mcp/) — Lightweight MCP server exposing `render_manim_animation`.

---

## Quick Verification

```bash
# 0. Install Python backend + MCP dependencies
python -m pip install -e "./backend[dev,telemetry,modal]" -e "./mcp"

# 1. Verify SQL <-> JSON contract parity
python scripts/check_contracts.py

# 2. Run backend unit, AST security, BYOK scrubbing, MCP & pipeline tests
python -m pytest backend/tests -v

# 3. Run web security, cross-language Node <-> Python parity tests & production build
npm --prefix web test
npm --prefix web run typecheck
NODE_OPTIONS=--max-old-space-size=1536 npm --prefix web run build
```
