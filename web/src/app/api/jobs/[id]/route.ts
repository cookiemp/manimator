import { NextResponse } from "next/server";
import { SAFE_ERROR_MESSAGES } from "@/lib/contracts";
import { isValidUuid } from "@/lib/security";
import { getSupabaseAdmin, rowToPublicJobView, type JobRow } from "@/lib/supabase";

const NO_STORE = { "cache-control": "no-store" };

export async function GET(
  _request: Request,
  context: { params: Promise<{ id: string }> }
) {
  const { id } = await context.params;
  if (!id || !isValidUuid(id)) {
    return NextResponse.json(
      { error_code: "INVALID_PROMPT", error_message: "Invalid job ID." },
      { status: 400, headers: NO_STORE }
    );
  }

  try {
    const supabase = getSupabaseAdmin();
    const { data, error } = await supabase.rpc("reconcile_stale_job", {
      p_job_id: id,
      p_stale_seconds: 420,
    });

    if (error) {
      return NextResponse.json(
        { error_code: "INTERNAL_ERROR", error_message: SAFE_ERROR_MESSAGES.INTERNAL_ERROR },
        { status: 500, headers: NO_STORE }
      );
    }

    const row = Array.isArray(data) && data.length > 0 ? (data[0] as JobRow) : null;
    if (!row) {
      return NextResponse.json(
        { error_code: "INVALID_PROMPT", error_message: "Job not found." },
        { status: 404, headers: NO_STORE }
      );
    }

    return NextResponse.json({ job: rowToPublicJobView(row) }, { status: 200, headers: NO_STORE });
  } catch {
    return NextResponse.json(
      { error_code: "INTERNAL_ERROR", error_message: SAFE_ERROR_MESSAGES.INTERNAL_ERROR },
      { status: 500, headers: NO_STORE }
    );
  }
}
