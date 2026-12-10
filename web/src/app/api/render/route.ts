import { NextResponse } from "next/server";
import { SAFE_ERROR_CODES, SAFE_ERROR_MESSAGES, type SafeErrorCode } from "@/lib/contracts";
import {
  canonicalizePrompt,
  computeIpHash,
  computePromptHash,
  extractNormalizedIp,
  isAllowedOrigin,
  isValidSha256Hex,
  isValidUuid,
  readBoundedText,
  scrubSecrets,
  sealByokKey,
  signModalDispatch,
  validateByokKeyFormat,
} from "@/lib/security";
import {
  cacheRowToPublicJobView,
  getSupabaseAdmin,
  type CacheRow,
  type EnqueueRpcRow,
} from "@/lib/supabase";

export const maxDuration = 30;

const MAX_BODY_BYTES = 16 * 1024;
const DISPATCH_TIMEOUT_MS = 20_000;
const HOSTED_IP_LIMIT_HOURLY = 5;
const HOSTED_DAILY_LIMIT = 50;
const BYOK_IP_LIMIT_HOURLY = 30;
const BYOK_DAILY_LIMIT = 100;
const MAX_CONCURRENT_INFLIGHT = 5;
const SAFE_CODE_SET = new Set<string>(SAFE_ERROR_CODES);

function errorJson(code: SafeErrorCode, status: number, extra?: Record<string, unknown>) {
  return NextResponse.json(
    {
      error_code: code,
      error_message: SAFE_ERROR_MESSAGES[code],
      ...(extra ?? {}),
    },
    { status, headers: { "cache-control": "no-store" } }
  );
}

export async function POST(request: Request) {
  if (!isAllowedOrigin(request)) {
    return errorJson("INVALID_PROMPT", 403);
  }

  const contentType = request.headers.get("content-type") ?? "";
  if (!contentType.toLowerCase().includes("application/json")) {
    return errorJson("INVALID_PROMPT", 415);
  }

  const rawByokHeader = request.headers.get("x-gemini-api-key")?.trim() ?? "";
  const isByok = rawByokHeader.length > 0;
  if (isByok && !validateByokKeyFormat(rawByokHeader)) {
    return errorJson("INVALID_BYOK_KEY", 400);
  }

  let rawBodyText: string | null;
  try {
    rawBodyText = await readBoundedText(request, MAX_BODY_BYTES);
  } catch {
    return errorJson("INVALID_PROMPT", 400);
  }
  if (rawBodyText === null) {
    return errorJson("INVALID_PROMPT", 413);
  }

  let parsedBody: unknown;
  try {
    parsedBody = JSON.parse(rawBodyText);
  } catch {
    return errorJson("INVALID_PROMPT", 400);
  }
  if (!parsedBody || typeof parsedBody !== "object" || Array.isArray(parsedBody)) {
    return errorJson("INVALID_PROMPT", 400);
  }

  const bodyObj = parsedBody as Record<string, unknown>;
  if (typeof bodyObj.prompt !== "string") {
    return errorJson("INVALID_PROMPT", 400);
  }

  let canonicalPrompt: string;
  try {
    canonicalPrompt = canonicalizePrompt(bodyObj.prompt);
  } catch {
    return errorJson("INVALID_PROMPT", 400);
  }

  const parentJobId =
    typeof bodyObj.parent_job_id === "string" && bodyObj.parent_job_id.trim()
      ? bodyObj.parent_job_id.trim()
      : null;
  const parentPromptHash =
    typeof bodyObj.parent_prompt_hash === "string" && bodyObj.parent_prompt_hash.trim()
      ? bodyObj.parent_prompt_hash.trim()
      : null;

  if (parentJobId && parentPromptHash) {
    return errorJson("INVALID_PROMPT", 400);
  }
  if (parentJobId && !isValidUuid(parentJobId)) {
    return errorJson("INVALID_PROMPT", 400);
  }
  if (parentPromptHash && !isValidSha256Hex(parentPromptHash)) {
    return errorJson("INVALID_PROMPT", 400);
  }

  const extraSecrets = [
    rawByokHeader,
    process.env.SUPABASE_SERVICE_ROLE_KEY,
    process.env.MODAL_WEBHOOK_HMAC_SECRET,
  ];

  let supabase;
  try {
    supabase = getSupabaseAdmin();
  } catch (err) {
    console.error("Supabase init failed:", scrubSecrets(String(err), extraSecrets));
    return errorJson("INTERNAL_ERROR", 500);
  }

  // Resolve previous_code strictly server-side (never accept client-supplied code)
  let previousCode: string | null = null;
  let resolvedParentJobId: string | null = parentJobId;
  if (parentJobId) {
    const { data: parentJob, error: parentErr } = await supabase
      .from("jobs")
      .select("generated_code, state")
      .eq("id", parentJobId)
      .eq("state", "COMPLETE")
      .maybeSingle();
    if (parentErr) {
      console.error("Parent job lookup failed:", scrubSecrets(parentErr.message, extraSecrets));
      return errorJson("INTERNAL_ERROR", 500);
    }
    if (!parentJob?.generated_code) {
      return errorJson("INVALID_PROMPT", 400);
    }
    previousCode = String(parentJob.generated_code);
  } else if (parentPromptHash) {
    const { data: parentCache, error: parentCacheErr } = await supabase
      .from("prompt_cache")
      .select("generated_code, source_job_id")
      .eq("prompt_hash", parentPromptHash)
      .maybeSingle();
    if (parentCacheErr) {
      console.error("Parent cache lookup failed:", scrubSecrets(parentCacheErr.message, extraSecrets));
      return errorJson("INTERNAL_ERROR", 500);
    }
    if (!parentCache?.generated_code) {
      return errorJson("INVALID_PROMPT", 400);
    }
    previousCode = String(parentCache.generated_code);
    if (typeof parentCache.source_job_id === "string" && isValidUuid(parentCache.source_job_id)) {
      resolvedParentJobId = parentCache.source_job_id;
    }
  }

  const promptHash = computePromptHash(canonicalPrompt, { previousCode });

  // 1. $0.00 Prompt Cache Fast-Path (before touching rate limits or Modal)
  const { data: cacheHits, error: cacheErr } = await supabase.rpc("increment_prompt_cache_hit", {
    p_prompt_hash: promptHash,
  });
  if (cacheErr) {
    console.error("Cache RPC failed:", scrubSecrets(cacheErr.message, extraSecrets));
    return errorJson("INTERNAL_ERROR", 500);
  }
  const cachedRow = Array.isArray(cacheHits) && cacheHits.length > 0 ? (cacheHits[0] as CacheRow) : null;
  if (cachedRow) {
    return NextResponse.json(
      {
        cached: true,
        job_id: cachedRow.source_job_id ?? null,
        prompt_hash: promptHash,
        job: cacheRowToPublicJobView(cachedRow),
      },
      { status: 200, headers: { "cache-control": "no-store" } }
    );
  }

  // Validate server crypto/dispatch env BEFORE consuming rate-limit quota
  const rateLimitSalt = process.env.RATE_LIMIT_SALT;
  const ingressUrl = process.env.MODAL_INGRESS_URL?.replace(/\/+$/, "");
  const hmacSecret = process.env.MODAL_WEBHOOK_HMAC_SECRET;
  const byokPubPem = process.env.BYOK_SEAL_PUBLIC_KEY;
  if (!rateLimitSalt || !ingressUrl || !hmacSecret || (isByok && !byokPubPem)) {
    return errorJson("INTERNAL_ERROR", 500);
  }

  // 2. Atomic Rate-Limit + Concurrency-Guard + QUEUED Job Insert RPC
  const ipHash = computeIpHash(extractNormalizedIp(request.headers), rateLimitSalt);
  const { data: enqueueRows, error: enqueueErr } = await supabase.rpc(
    "enqueue_job_with_rate_limit",
    {
      p_prompt: canonicalPrompt,
      p_prompt_hash: promptHash,
      p_parent_job_id: resolvedParentJobId,
      p_ip_hash: ipHash,
      p_is_byok: isByok,
      p_ip_limit: isByok ? BYOK_IP_LIMIT_HOURLY : HOSTED_IP_LIMIT_HOURLY,
      p_daily_limit: isByok ? BYOK_DAILY_LIMIT : HOSTED_DAILY_LIMIT,
      p_max_inflight: MAX_CONCURRENT_INFLIGHT,
      p_stale_seconds: 420,
    }
  );

  if (enqueueErr || !Array.isArray(enqueueRows) || enqueueRows.length === 0) {
    console.error("enqueue_job_with_rate_limit failed:", scrubSecrets(String(enqueueErr?.message ?? ""), extraSecrets));
    return errorJson("INTERNAL_ERROR", 500);
  }

  const decision = enqueueRows[0] as EnqueueRpcRow;
  if (!decision.allowed || !decision.job_id) {
    const reason: SafeErrorCode = SAFE_CODE_SET.has(decision.reason)
      ? (decision.reason as SafeErrorCode)
      : "INTERNAL_ERROR";
    const status =
      reason === "CONCURRENCY_LIMIT_EXCEEDED"
        ? 503
        : reason === "RATE_LIMIT_EXCEEDED" || reason === "DAILY_CAP_EXCEEDED"
          ? 429
          : reason === "INTERNAL_ERROR"
            ? 500
            : 400;
    return errorJson(reason, status, {
      byok_available: !isByok && (reason === "RATE_LIMIT_EXCEEDED" || reason === "DAILY_CAP_EXCEEDED"),
    });
  }

  const jobId = decision.job_id;

  // 3. Seal BYOK key with RSA-OAEP-SHA256 (job-bound, 600s TTL)
  let sealedByok: string | null = null;
  if (isByok && byokPubPem) {
    try {
      sealedByok = sealByokKey(rawByokHeader, jobId, byokPubPem);
    } catch (err) {
      console.error("BYOK seal failed:", scrubSecrets(String(err), extraSecrets));
      await supabase
        .from("jobs")
        .update({ state: "FAILED", error_code: "INTERNAL_ERROR" })
        .eq("id", jobId)
        .eq("state", "QUEUED");
      return errorJson("INTERNAL_ERROR", 500);
    }
  }

  // 4. HMAC-signed async dispatch to Modal Slim Ingress
  const dispatchBody = JSON.stringify({
    job_id: jobId,
    sealed_byok: sealedByok,
    previous_code: previousCode,
  });
  const { timestamp, signature } = signModalDispatch(hmacSecret, dispatchBody);

  try {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), DISPATCH_TIMEOUT_MS);
    try {
      const resp = await fetch(`${ingressUrl}/dispatch`, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "x-timestamp": timestamp,
          "x-signature": signature,
        },
        body: dispatchBody,
        signal: controller.signal,
      });
      if (!resp.ok) {
        throw new Error(`Modal ingress returned HTTP ${resp.status}`);
      }
    } finally {
      clearTimeout(timer);
    }
  } catch (err) {
    console.error("Modal dispatch error:", scrubSecrets(String(err), extraSecrets));
    try {
      const { data: failedRow } = await supabase
        .from("jobs")
        .update({ state: "FAILED", error_code: "DISPATCH_FAILED" })
        .eq("id", jobId)
        .eq("state", "QUEUED")
        .select("id")
        .maybeSingle();

      // If 0 rows updated, Modal may have already claimed the job right before our fetch timed out
      if (!failedRow) {
        const { data: current } = await supabase
          .from("jobs")
          .select("state")
          .eq("id", jobId)
          .maybeSingle();
        if (current && current.state !== "QUEUED" && current.state !== "FAILED") {
          return NextResponse.json(
            { cached: false, job_id: jobId, state: current.state },
            { status: 202, headers: { "cache-control": "no-store" } }
          );
        }
      }
    } catch {
      // Best-effort cleanup; stale-job reconciliation will clean up if DB is unreachable
    }
    return errorJson("DISPATCH_FAILED", 502);
  }

  return NextResponse.json(
    {
      cached: false,
      job_id: jobId,
      state: "QUEUED",
    },
    { status: 202, headers: { "cache-control": "no-store" } }
  );
}
