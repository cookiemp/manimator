import contractJson from "../../../contracts/job-contract.json" with { type: "json" };

export const PROMPT_VERSION: string = contractJson.promptVersion;

export const JOB_STATES = contractJson.jobStates as unknown as readonly [
  "QUEUED",
  "PLAN",
  "GENERATE_CODE",
  "AST_STATIC_VALIDATE",
  "SANDBOX_RENDER_DRAFT",
  "VISUAL_QA_CRITIC",
  "FIX_ERROR",
  "FINAL_RENDER_UPLOAD",
  "COMPLETE",
  "FAILED",
];

export type JobState = (typeof JOB_STATES)[number];

export const TERMINAL_STATES: ReadonlySet<JobState> = new Set(
  contractJson.terminalStates as JobState[]
);

export const DEFECT_TYPES = contractJson.defectTypes as unknown as readonly [
  "blank_frame",
  "text_clipped_offscreen",
  "severe_overlap",
  "wrong_subject",
];

export type DefectType = (typeof DEFECT_TYPES)[number];

export const SAFE_ERROR_CODES = contractJson.safeErrorCodes as unknown as readonly [
  "INVALID_PROMPT",
  "INVALID_BYOK_KEY",
  "RATE_LIMIT_EXCEEDED",
  "DAILY_CAP_EXCEEDED",
  "CONCURRENCY_LIMIT_EXCEEDED",
  "DISPATCH_FAILED",
  "LLM_UNAVAILABLE",
  "LLM_RATE_LIMITED",
  "AST_VALIDATION_FAILED",
  "SANDBOX_RENDER_FAILED",
  "SANDBOX_TIMEOUT",
  "VIDEO_TOO_LARGE",
  "STORAGE_UPLOAD_FAILED",
  "WORKER_TIMEOUT",
  "INTERNAL_ERROR",
];

export type SafeErrorCode = (typeof SAFE_ERROR_CODES)[number];

export const SAFE_ERROR_MESSAGES: Record<SafeErrorCode, string> = {
  INVALID_PROMPT: "Prompt must be between 1 and 1,500 characters.",
  INVALID_BYOK_KEY: "The provided Gemini API key is invalid or unauthorized.",
  RATE_LIMIT_EXCEEDED: "Hourly rate limit reached. Try again later or enable BYOK mode.",
  DAILY_CAP_EXCEEDED: "Daily hosted render cap reached. Try again tomorrow or enable BYOK mode.",
  CONCURRENCY_LIMIT_EXCEEDED: "Too many animations are rendering right now. Please retry shortly.",
  DISPATCH_FAILED: "Could not dispatch the render worker. Please retry.",
  LLM_UNAVAILABLE: "The AI code generator is temporarily unavailable. Please retry.",
  LLM_RATE_LIMITED: "Upstream AI model rate limit reached. Please retry shortly.",
  AST_VALIDATION_FAILED: "Generated animation code failed safety or ManimCE validation.",
  SANDBOX_RENDER_FAILED: "Manim failed to render this animation after retries.",
  SANDBOX_TIMEOUT: "Animation rendering exceeded the sandbox time limit.",
  VIDEO_TOO_LARGE: "Rendered video exceeded the 12 MB output size limit.",
  STORAGE_UPLOAD_FAILED: "Failed to store the rendered animation. Please retry.",
  WORKER_TIMEOUT: "The render job timed out before completion.",
  INTERNAL_ERROR: "An unexpected internal error occurred.",
};

export interface VisualQAResult {
  passed: boolean;
  defects: DefectType[];
  fix_instruction: string;
}

export interface PublicJobView {
  id: string;
  prompt: string;
  state: JobState;
  attempt_code: number;
  attempt_visual: number;
  is_byok: boolean;
  is_preset: boolean;
  visual_qa_warning: boolean;
  generated_code: string | null;
  video_url: string | null;
  keyframe_urls: string[];
  visual_qa_result: VisualQAResult | null;
  error_code: SafeErrorCode | null;
  error_message: string | null;
  langfuse_trace_id: string | null;
  latency_ms: number | null;
  estimated_cost_usd: number | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface PresetView {
  prompt_hash: string;
  preset_title: string;
  canonical_prompt: string;
  generated_code: string;
  video_url: string;
  keyframe_urls: string[];
  visual_qa_result: VisualQAResult | null;
  langfuse_trace_id: string | null;
  source_job_id: string | null;
  hit_count: number;
}
