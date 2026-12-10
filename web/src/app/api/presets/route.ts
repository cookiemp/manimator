import { NextResponse } from "next/server";
import { SAFE_ERROR_MESSAGES } from "@/lib/contracts";
import { cacheRowToPresetView, getSupabaseAdmin, type CacheRow } from "@/lib/supabase";

export async function GET() {
  try {
    const supabase = getSupabaseAdmin();
    const { data, error } = await supabase
      .from("prompt_cache")
      .select(
        "prompt_hash, prompt_version, canonical_prompt, generated_code, video_url, keyframe_urls, visual_qa_result, langfuse_trace_id, source_job_id, is_preset, preset_title, hit_count"
      )
      .eq("is_preset", true)
      .order("created_at", { ascending: true })
      .limit(12);

    if (error) {
      return NextResponse.json(
        { error_code: "INTERNAL_ERROR", error_message: SAFE_ERROR_MESSAGES.INTERNAL_ERROR },
        { status: 500, headers: { "cache-control": "no-store" } }
      );
    }

    const presets = (data ?? []).map((row) => cacheRowToPresetView(row as CacheRow));
    return NextResponse.json(
      { presets },
      {
        status: 200,
        headers: {
          "cache-control": "public, s-maxage=60, stale-while-revalidate=300",
        },
      }
    );
  } catch {
    return NextResponse.json(
      { error_code: "INTERNAL_ERROR", error_message: SAFE_ERROR_MESSAGES.INTERNAL_ERROR },
      { status: 500, headers: { "cache-control": "no-store" } }
    );
  }
}
