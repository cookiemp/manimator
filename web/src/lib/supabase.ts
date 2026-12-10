import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import {
  SAFE_ERROR_MESSAGES,
  type PresetView,
  type PublicJobView,
  type SafeErrorCode,
  type VisualQAResult,
} from "./contracts";

const STORAGE_BUCKET_PREFIX = "/storage/v1/object/public/manimator-videos/";

let _cachedClient: SupabaseClient | null = null;

export function getSupabaseAdmin(): SupabaseClient {
  if (_cachedClient) return _cachedClient;
  const url = process.env.SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  if (!url || !key) {
    throw new Error("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set.");
  }
  _cachedClient = createClient(url, key, {
    auth: { persistSession: false, autoRefreshToken: false },
  });
  return _cachedClient;
}

export function sanitizeStorageMediaUrl(rawUrl: string | null | undefined, expectedExt: ".mp4" | ".png"): string | null {
  if (!rawUrl || typeof rawUrl !== "string") return null;
  const sbRaw = process.env.SUPABASE_URL;
  if (!sbRaw) return null;
  try {
    const sb = new URL(sbRaw);
    const media = new URL(rawUrl);
    if (sb.protocol !== "https:" || media.protocol !== "https:") return null;
    if (media.origin.toLowerCase() !== sb.origin.toLowerCase()) return null;
    if (media.username || media.password || media.search || media.hash) return null;
    if (!media.pathname.startsWith(STORAGE_BUCKET_PREFIX)) return null;
    if (!media.pathname.endsWith(expectedExt)) return null;
    const lowerPath = media.pathname.toLowerCase();
    if (
      media.pathname.split("/").includes("..") ||
      lowerPath.includes("%2e") ||
      lowerPath.includes("%2f") ||
      lowerPath.includes("%5c")
    ) {
      return null;
    }
    return media.toString();
  } catch {
    return null;
  }
}

function sanitizeKeyframeUrls(urls: string[] | null | undefined): string[] {
  if (!Array.isArray(urls)) return [];
  const out: string[] = [];
  for (const u of urls) {
    const clean = sanitizeStorageMediaUrl(u, ".png");
    if (clean) out.push(clean);
  }
  return out;
}

export interface JobRow {
  id: string;
  prompt: string;
  prompt_hash: string;
  parent_job_id: string | null;
  state: PublicJobView["state"];
  attempt_code: number;
  attempt_visual: number;
  is_byok: boolean;
  is_preset: boolean;
  visual_qa_warning: boolean;
  generated_code: string | null;
  video_url: string | null;
  keyframe_urls: string[] | null;
  visual_qa_result: VisualQAResult | null;
  error_code: SafeErrorCode | null;
  langfuse_trace_id: string | null;
  latency_ms: number | null;
  estimated_cost_usd: number | string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface CacheRow {
  prompt_hash: string;
  prompt_version: string;
  canonical_prompt: string;
  generated_code: string;
  video_url: string;
  keyframe_urls: string[] | null;
  visual_qa_result: VisualQAResult | null;
  langfuse_trace_id: string | null;
  source_job_id: string | null;
  is_preset: boolean;
  preset_title: string | null;
  hit_count: number;
}

export interface EnqueueRpcRow {
  allowed: boolean;
  reason: string;
  job_id: string | null;
  ip_count: number;
  daily_count: number;
  inflight_count: number;
}

export function rowToPublicJobView(row: JobRow): PublicJobView {
  const errCode = row.error_code ?? null;
  return {
    id: row.id,
    prompt: row.prompt,
    state: row.state,
    attempt_code: Number(row.attempt_code ?? 0),
    attempt_visual: Number(row.attempt_visual ?? 0),
    is_byok: Boolean(row.is_byok),
    is_preset: Boolean(row.is_preset),
    visual_qa_warning: Boolean(row.visual_qa_warning),
    generated_code: row.generated_code ?? null,
    video_url: sanitizeStorageMediaUrl(row.video_url, ".mp4"),
    keyframe_urls: sanitizeKeyframeUrls(row.keyframe_urls),
    visual_qa_result: row.visual_qa_result ?? null,
    error_code: errCode,
    error_message: errCode ? SAFE_ERROR_MESSAGES[errCode] ?? SAFE_ERROR_MESSAGES.INTERNAL_ERROR : null,
    langfuse_trace_id: row.langfuse_trace_id ?? null,
    latency_ms: row.latency_ms !== null && row.latency_ms !== undefined ? Number(row.latency_ms) : null,
    estimated_cost_usd:
      row.estimated_cost_usd !== null && row.estimated_cost_usd !== undefined
        ? Number(row.estimated_cost_usd)
        : null,
    created_at: row.created_at ?? null,
    updated_at: row.updated_at ?? null,
  };
}

export function cacheRowToPublicJobView(row: CacheRow): PublicJobView {
  return {
    id: row.source_job_id ?? `cache-${row.prompt_hash.slice(0, 12)}`,
    prompt: row.canonical_prompt,
    state: "COMPLETE",
    attempt_code: 0,
    attempt_visual: 0,
    is_byok: false,
    is_preset: Boolean(row.is_preset),
    visual_qa_warning: false,
    generated_code: row.generated_code,
    video_url: sanitizeStorageMediaUrl(row.video_url, ".mp4"),
    keyframe_urls: sanitizeKeyframeUrls(row.keyframe_urls),
    visual_qa_result: row.visual_qa_result ?? null,
    error_code: null,
    error_message: null,
    langfuse_trace_id: row.langfuse_trace_id ?? null,
    latency_ms: 0,
    estimated_cost_usd: 0,
    created_at: null,
    updated_at: null,
  };
}

export function cacheRowToPresetView(row: CacheRow): PresetView {
  return {
    prompt_hash: row.prompt_hash,
    preset_title: row.preset_title ?? row.canonical_prompt.slice(0, 48),
    canonical_prompt: row.canonical_prompt,
    generated_code: row.generated_code,
    video_url: sanitizeStorageMediaUrl(row.video_url, ".mp4") ?? "",
    keyframe_urls: sanitizeKeyframeUrls(row.keyframe_urls),
    visual_qa_result: row.visual_qa_result ?? null,
    langfuse_trace_id: row.langfuse_trace_id ?? null,
    source_job_id: row.source_job_id ?? null,
    hit_count: Number(row.hit_count ?? 0),
  };
}
