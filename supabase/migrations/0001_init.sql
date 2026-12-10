-- Manimator V2 initial schema, FORCE RLS, locked-down atomic RPCs, and Storage bucket.
-- Idempotent Postgres 17 migration following supabase-postgres-best-practices.

-- 1. Jobs table (single source of truth for job state machine)
create table if not exists public.jobs (
  id uuid primary key default gen_random_uuid(),
  prompt text not null,
  prompt_hash text not null,
  parent_job_id uuid references public.jobs(id) on delete set null,
  worker_run_id text,
  state text not null default 'QUEUED',
  attempt_code integer not null default 0 check (attempt_code >= 0),
  attempt_visual integer not null default 0 check (attempt_visual >= 0),
  is_byok boolean not null default false,
  is_preset boolean not null default false,
  visual_qa_warning boolean not null default false,
  generated_code text,
  video_url text,
  keyframe_urls jsonb not null default '[]'::jsonb,
  visual_qa_result jsonb,
  error_code text,
  langfuse_trace_id text,
  latency_ms integer check (latency_ms is null or latency_ms >= 0),
  estimated_cost_usd numeric(10, 6) check (estimated_cost_usd is null or estimated_cost_usd >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'jobs_state_check'
      and conrelid = 'public.jobs'::regclass
  ) then
    alter table public.jobs
      add constraint jobs_state_check check (
        state in (
          -- BEGIN_CONTRACT:jobStates
          'QUEUED',
          'PLAN',
          'GENERATE_CODE',
          'AST_STATIC_VALIDATE',
          'SANDBOX_RENDER_DRAFT',
          'VISUAL_QA_CRITIC',
          'FIX_ERROR',
          'FINAL_RENDER_UPLOAD',
          'COMPLETE',
          'FAILED'
          -- END_CONTRACT:jobStates
        )
      );
  end if;
end $$;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'jobs_error_code_check'
      and conrelid = 'public.jobs'::regclass
  ) then
    alter table public.jobs
      add constraint jobs_error_code_check check (
        error_code is null or error_code in (
          -- BEGIN_CONTRACT:safeErrorCodes
          'INVALID_PROMPT',
          'INVALID_BYOK_KEY',
          'RATE_LIMIT_EXCEEDED',
          'DAILY_CAP_EXCEEDED',
          'CONCURRENCY_LIMIT_EXCEEDED',
          'DISPATCH_FAILED',
          'LLM_UNAVAILABLE',
          'LLM_RATE_LIMITED',
          'AST_VALIDATION_FAILED',
          'SANDBOX_RENDER_FAILED',
          'SANDBOX_TIMEOUT',
          'VIDEO_TOO_LARGE',
          'STORAGE_UPLOAD_FAILED',
          'WORKER_TIMEOUT',
          'INTERNAL_ERROR'
          -- END_CONTRACT:safeErrorCodes
        )
      );
  end if;
end $$;

create index if not exists idx_jobs_created_at
  on public.jobs (created_at desc);

create index if not exists idx_jobs_active_updated
  on public.jobs (updated_at)
  where state not in ('COMPLETE', 'FAILED');

create index if not exists idx_jobs_parent_job_id
  on public.jobs (parent_job_id)
  where parent_job_id is not null;

-- Server-side updated_at trigger eliminates client/DB clock skew on stale-job reconciliation
create or replace function public.set_jobs_updated_at()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  new.updated_at := now();
  return new;
end;
$$;

create or replace trigger trg_jobs_set_updated_at
  before update on public.jobs
  for each row
  execute function public.set_jobs_updated_at();

-- 2. Prompt cache table ($0.00 instant hits + curated presets)
create table if not exists public.prompt_cache (
  prompt_hash text primary key,
  prompt_version text not null,
  canonical_prompt text not null,
  generated_code text not null,
  video_url text not null,
  video_size_bytes bigint not null default 0 check (video_size_bytes >= 0),
  keyframe_urls jsonb not null default '[]'::jsonb,
  visual_qa_result jsonb,
  langfuse_trace_id text,
  source_job_id uuid references public.jobs(id) on delete set null,
  is_preset boolean not null default false,
  preset_title text,
  hit_count bigint not null default 0 check (hit_count >= 0),
  last_accessed_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);

create index if not exists idx_prompt_cache_presets
  on public.prompt_cache (created_at asc)
  where is_preset = true;

create index if not exists idx_prompt_cache_eviction
  on public.prompt_cache (last_accessed_at asc)
  where is_preset = false;

-- 3. Rate limits table (hourly per-IP + daily global buckets, isolated hosted vs BYOK)
create table if not exists public.rate_limits (
  bucket_key text primary key,
  count integer not null default 0 check (count >= 0),
  window_expires_at timestamptz not null
);

create index if not exists idx_rate_limits_expires
  on public.rate_limits (window_expires_at);

-- 4. FORCE Row-Level Security & zero direct anon/authenticated privileges
alter table public.jobs enable row level security;
alter table public.jobs force row level security;

alter table public.prompt_cache enable row level security;
alter table public.prompt_cache force row level security;

alter table public.rate_limits enable row level security;
alter table public.rate_limits force row level security;

revoke all on table public.jobs, public.prompt_cache, public.rate_limits
  from public, anon, authenticated;

grant all on table public.jobs, public.prompt_cache, public.rate_limits
  to service_role;

-- 5. Atomic rate-limit + concurrency-guard + QUEUED job insert RPC (service_role only)
create or replace function public.enqueue_job_with_rate_limit(
  p_prompt text,
  p_prompt_hash text,
  p_parent_job_id uuid,
  p_ip_hash text,
  p_is_byok boolean,
  p_ip_limit integer,
  p_daily_limit integer,
  p_max_inflight integer default 5,
  p_stale_seconds integer default 420
)
returns table (
  allowed boolean,
  reason text,
  job_id uuid,
  ip_count integer,
  daily_count integer,
  inflight_count integer
)
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_mode text;
  v_ip_bucket text;
  v_daily_bucket text;
  v_ip_count integer;
  v_daily_count integer;
  v_inflight integer;
  v_hour_expiry timestamptz;
  v_day_expiry timestamptz;
  v_job_id uuid;
begin
  if p_ip_hash is null or length(trim(p_ip_hash)) = 0
     or p_is_byok is null
     or p_prompt is null or length(trim(p_prompt)) = 0
     or p_prompt_hash is null or length(trim(p_prompt_hash)) = 0
     or p_stale_seconds is null or p_stale_seconds <= 0 then
    return query select false, 'INTERNAL_ERROR'::text, null::uuid, 0, 0, 0;
    return;
  end if;

  if p_max_inflight is null or p_max_inflight <= 0 then
    return query select false, 'CONCURRENCY_LIMIT_EXCEEDED'::text, null::uuid, 0, 0, 0;
    return;
  end if;

  if p_ip_limit is null or p_ip_limit <= 0 then
    return query select false, 'RATE_LIMIT_EXCEEDED'::text, null::uuid, 0, 0, 0;
    return;
  end if;

  if p_daily_limit is null or p_daily_limit <= 0 then
    return query select false, 'DAILY_CAP_EXCEEDED'::text, null::uuid, 0, 0, 0;
    return;
  end if;

  -- Serialize active-job admission to eliminate TOCTOU concurrency bypasses
  perform pg_advisory_xact_lock(hashtext('manimator:inflight'));

  select count(*)::integer into v_inflight
  from public.jobs
  where state not in ('COMPLETE', 'FAILED')
    and updated_at > now() - make_interval(secs => p_stale_seconds);

  if v_inflight >= p_max_inflight then
    return query select false, 'CONCURRENCY_LIMIT_EXCEEDED'::text, null::uuid, 0, 0, v_inflight;
    return;
  end if;

  v_mode := case when p_is_byok then 'byok' else 'hosted' end;
  v_hour_expiry := date_trunc('hour', now(), 'UTC') + interval '1 hour';
  v_day_expiry := (date_trunc('day', now() at time zone 'UTC') + interval '1 day') at time zone 'UTC';
  v_ip_bucket := v_mode || ':ip:' || p_ip_hash || ':' || to_char(now() at time zone 'UTC', 'YYYY-MM-DD"T"HH24');
  v_daily_bucket := v_mode || ':global:' || to_char(now() at time zone 'UTC', 'YYYY-MM-DD');

  -- Step 1: Check and increment per-IP hourly bucket FIRST (blocked IPs never touch global cap)
  insert into public.rate_limits (bucket_key, count, window_expires_at)
  values (v_ip_bucket, 1, v_hour_expiry)
  on conflict (bucket_key) do update
    set count = public.rate_limits.count + 1
    where public.rate_limits.count < p_ip_limit
  returning public.rate_limits.count into v_ip_count;

  if v_ip_count is null then
    return query select false, 'RATE_LIMIT_EXCEEDED'::text, null::uuid, p_ip_limit, 0, v_inflight;
    return;
  end if;

  -- Step 2: Check and increment daily global bucket (hosted or BYOK)
  insert into public.rate_limits (bucket_key, count, window_expires_at)
  values (v_daily_bucket, 1, v_day_expiry)
  on conflict (bucket_key) do update
    set count = public.rate_limits.count + 1
    where public.rate_limits.count < p_daily_limit
  returning public.rate_limits.count into v_daily_count;

  if v_daily_count is null then
    update public.rate_limits
      set count = greatest(0, count - 1)
      where bucket_key = v_ip_bucket;
    return query select false, 'DAILY_CAP_EXCEEDED'::text, null::uuid, greatest(0, v_ip_count - 1), p_daily_limit, v_inflight;
    return;
  end if;

  -- Step 3: Insert QUEUED job row inside the exact same transaction
  insert into public.jobs (prompt, prompt_hash, parent_job_id, is_byok, state)
  values (p_prompt, p_prompt_hash, p_parent_job_id, p_is_byok, 'QUEUED')
  returning id into v_job_id;

  return query select true, 'OK'::text, v_job_id, v_ip_count, v_daily_count, v_inflight + 1;
end;
$$;

revoke all on function public.enqueue_job_with_rate_limit(text, text, uuid, text, boolean, integer, integer, integer, integer)
  from public, anon, authenticated;

grant execute on function public.enqueue_job_with_rate_limit(text, text, uuid, text, boolean, integer, integer, integer, integer)
  to service_role;

-- 6. Atomic prompt_cache hit counter RPC (service_role only)
create or replace function public.increment_prompt_cache_hit(p_prompt_hash text)
returns setof public.prompt_cache
language sql
security definer
set search_path = ''
as $$
  update public.prompt_cache
     set hit_count = hit_count + 1,
         last_accessed_at = now()
   where prompt_hash = p_prompt_hash
  returning *;
$$;

revoke all on function public.increment_prompt_cache_hit(text)
  from public, anon, authenticated;

grant execute on function public.increment_prompt_cache_hit(text)
  to service_role;

-- 7. Atomic server-clock stale-job reconciliation RPC (service_role only)
create or replace function public.reconcile_stale_job(
  p_job_id uuid,
  p_stale_seconds integer default 420
)
returns setof public.jobs
language plpgsql
security definer
set search_path = ''
as $$
begin
  update public.jobs
     set state = 'FAILED',
         error_code = 'WORKER_TIMEOUT'
   where id = p_job_id
     and state not in ('COMPLETE', 'FAILED')
     and updated_at < now() - make_interval(secs => greatest(1, coalesce(p_stale_seconds, 420)));

  return query
    select * from public.jobs where id = p_job_id;
end;
$$;

revoke all on function public.reconcile_stale_job(uuid, integer)
  from public, anon, authenticated;

grant execute on function public.reconcile_stale_job(uuid, integer)
  to service_role;

-- 8. Storage bucket for immutable rendered videos & keyframes (public CDN read, no anon listing)
insert into storage.buckets (id, name, public, file_size_limit, allowed_mime_types)
values (
  'manimator-videos',
  'manimator-videos',
  true,
  15728640,
  array['video/mp4', 'image/png']
)
on conflict (id) do update
  set public = excluded.public,
      file_size_limit = excluded.file_size_limit,
      allowed_mime_types = excluded.allowed_mime_types;
