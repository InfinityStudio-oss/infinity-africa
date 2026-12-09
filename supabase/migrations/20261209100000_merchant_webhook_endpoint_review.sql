-- Super Admin review of merchant webhook endpoints.
--
-- WHAT THIS IS FOR. Super Admins need to see which businesses have a
-- webhook URL configured, so they can check it against what they know
-- about the business when reviewing legitimacy or an abuse report. It is
-- a human review record. Nothing here classifies a merchant, and no
-- review state is read by any payment, payout, withdrawal, webhook
-- delivery or suspension path - a state is a note for people, not a
-- switch.
--
-- WHAT THIS ADDS
--
--   1. public.merchant_webhook_reviews - at most one row per merchant:
--      the current review state, a private Super Admin note, and who set
--      it when. No row means "Unreviewed". The history of changes is in
--      public.audit_logs (the API writes one row per state or note change,
--      without the note text and without the URL), so this table only
--      holds the current state.
--
--   2. merchants.webhook_url_updated_at - when webhook_url last changed.
--      Nothing recorded that before: merchants.updated_at moves on every
--      merchant edit, so it cannot answer "when did they change their
--      endpoint". Stamped by a trigger that fires only when webhook_url
--      itself changes. Existing rows stay NULL (unknown) - there is no
--      honest value to backfill.
--
--   3. public.admin_list_webhook_endpoints(...) - one read-only query
--      for the review screen: search, review-state filter, configured
--      filter and paging done in Postgres. Review-state filtering needs
--      the merchants/reviews join ("Unreviewed" means no row OR a row in
--      that state), which PostgREST cannot express without shipping id
--      lists in the URL.
--
-- WHAT THIS DOES NOT DO. It does not change webhook_url, the signing
-- secret, subscribed events, or any delivery row. It does not touch
-- merchants.status. The trigger writes only webhook_url_updated_at.
--
-- SECURITY
--   - merchant_webhook_reviews: RLS on, no policies - anon and
--     authenticated can read nothing (notes are private to Super Admin).
--     The API reaches it with the service role behind require_super_admin
--     (role check + MFA).
--   - The list function is security definer with a pinned search_path and
--     execute granted to service_role only, the same shape as
--     admin_overview_money. It returns the raw webhook_url to the API
--     process, which redacts it before anything is sent to a browser
--     (app/core/webhook_url_display.py). The encrypted signing secret
--     never leaves Postgres: only `is not null` is returned.
--   - Delivery health is the latest webhook_events row's status, response
--     code and time. payload and target_url are never selected.
--
-- ROLLBACK: drop the function, the trigger + its function, the table and
-- the column. Nothing else reads them.

begin;

-- 1. Review state -----------------------------------------------------------

create table if not exists public.merchant_webhook_reviews (
  merchant_id uuid primary key references public.merchants (id) on delete cascade,

  review_state text not null default 'unreviewed'
    check (review_state in ('unreviewed', 'legitimate_confirmed', 'needs_more_information', 'escalated')),

  -- Private Super Admin note. Bounded so a note stays a note.
  note text check (note is null or char_length(note) <= 2000),

  reviewed_by uuid references auth.users (id) on delete set null,
  reviewed_at timestamptz,

  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

comment on table public.merchant_webhook_reviews is
  'Super Admin human review of a merchant''s webhook endpoint. One row per merchant; no row = unreviewed. Informational only: no payment, delivery or suspension path reads it. Change history is in audit_logs (without note text or URL).';
comment on column public.merchant_webhook_reviews.review_state is
  'unreviewed | legitimate_confirmed | needs_more_information | escalated. A human decision based on evidence; never set automatically.';
comment on column public.merchant_webhook_reviews.note is
  'Private Super Admin note. Never written to audit_logs or application logs.';

create index if not exists merchant_webhook_reviews_state_idx
  on public.merchant_webhook_reviews (review_state);

drop trigger if exists merchant_webhook_reviews_set_updated_at on public.merchant_webhook_reviews;
create trigger merchant_webhook_reviews_set_updated_at
  before update on public.merchant_webhook_reviews
  for each row execute function public.set_updated_at();

alter table public.merchant_webhook_reviews enable row level security;

revoke all on table public.merchant_webhook_reviews from anon;
revoke all on table public.merchant_webhook_reviews from authenticated;

-- 2. When the endpoint last changed ----------------------------------------

alter table public.merchants
  add column if not exists webhook_url_updated_at timestamptz;

comment on column public.merchants.webhook_url_updated_at is
  'When webhook_url last changed (set by trigger). NULL = unknown: changes before 2026-12-09 were not recorded.';

create or replace function public.stamp_merchant_webhook_url_updated_at()
returns trigger
language plpgsql
set search_path = pg_catalog, public, pg_temp
as $$
begin
  new.webhook_url_updated_at := now();
  return new;
end;
$$;

-- Trigger-only. Same least-privilege shape as every other function
-- (20261206120100_function_execute_least_privilege).
revoke all on function public.stamp_merchant_webhook_url_updated_at() from public;
revoke all on function public.stamp_merchant_webhook_url_updated_at() from anon;
revoke all on function public.stamp_merchant_webhook_url_updated_at() from authenticated;
grant execute on function public.stamp_merchant_webhook_url_updated_at() to service_role;

-- `update of webhook_url` + the WHEN clause: fires only when the URL
-- itself changes, so ordinary merchant edits leave the stamp alone.
drop trigger if exists merchants_stamp_webhook_url_updated_at on public.merchants;
create trigger merchants_stamp_webhook_url_updated_at
  before update of webhook_url on public.merchants
  for each row
  when (old.webhook_url is distinct from new.webhook_url)
  execute function public.stamp_merchant_webhook_url_updated_at();

-- 3. The review list --------------------------------------------------------

create or replace function public.admin_list_webhook_endpoints(
  p_search text default null,
  p_review_state text default null,
  p_configured boolean default null,
  p_limit integer default 20,
  p_offset integer default 0
)
returns table (
  merchant_id uuid,
  merchant_code text,
  business_name text,
  account_status text,
  kyc_status text,
  webhook_url text,
  webhook_url_updated_at timestamptz,
  has_signing_secret boolean,
  review_state text,
  review_note text,
  reviewed_by uuid,
  reviewed_at timestamptz,
  last_delivery_status text,
  last_delivery_response_code integer,
  last_delivery_at timestamptz,
  total_count bigint
)
language sql
stable
security definer
set search_path = pg_catalog, public, pg_temp
as $$
  with params as (
    select
      nullif(btrim(coalesce(p_search, '')), '') as term,
      -- LIKE wildcards in the operator's input are literal characters.
      '%' || replace(replace(replace(btrim(coalesce(p_search, '')), '\', '\\'), '%', '\%'), '_', '\_') || '%' as pattern,
      least(greatest(coalesce(p_limit, 20), 1), 100) as lim,
      greatest(coalesce(p_offset, 0), 0) as off
  ),
  filtered as (
    select
      m.id,
      m.merchant_code::text as merchant_code,
      m.business_name,
      m.status,
      m.kyc_status,
      m.webhook_url,
      m.webhook_url_updated_at,
      (m.webhook_secret_encrypted is not null) as has_signing_secret,
      coalesce(r.review_state, 'unreviewed') as review_state,
      r.note,
      r.reviewed_by,
      r.reviewed_at
    from public.merchants m
    left join public.merchant_webhook_reviews r on r.merchant_id = m.id
    cross join params
    where (p_configured is null
           or (nullif(btrim(coalesce(m.webhook_url, '')), '') is not null) = p_configured)
      and (p_review_state is null
           or coalesce(r.review_state, 'unreviewed') = p_review_state)
      and (params.term is null
           or m.business_name ilike params.pattern escape '\'
           or m.merchant_code::text ilike params.pattern escape '\'
           or m.id::text = lower(params.term))
  ),
  paged as (
    select f.*, count(*) over () as total_count
    from filtered f
    order by f.business_name, f.id
    limit (select lim from params)
    offset (select off from params)
  )
  select
    p.id,
    p.merchant_code,
    p.business_name,
    p.status,
    p.kyc_status,
    p.webhook_url,
    p.webhook_url_updated_at,
    p.has_signing_secret,
    p.review_state,
    p.note,
    p.reviewed_by,
    p.reviewed_at,
    d.status,
    d.response_status_code,
    d.created_at,
    p.total_count
  from paged p
  left join lateral (
    -- Status, code and time only. payload and target_url are never read.
    select we.status, we.response_status_code, we.created_at
    from public.webhook_events we
    where we.merchant_id = p.id
    order by we.created_at desc
    limit 1
  ) d on true
  order by p.business_name, p.id;
$$;

comment on function public.admin_list_webhook_endpoints(text, text, boolean, integer, integer) is
  'Super Admin webhook endpoint review list: merchants with their (raw, to be redacted by the API) webhook_url, whether a signing secret exists, review state, and latest delivery status. Search by business name, merchant code or id; filter by review state and configured. Read-only; service_role only.';

revoke all on function public.admin_list_webhook_endpoints(text, text, boolean, integer, integer) from public;
revoke all on function public.admin_list_webhook_endpoints(text, text, boolean, integer, integer) from anon;
revoke all on function public.admin_list_webhook_endpoints(text, text, boolean, integer, integer) from authenticated;
grant execute on function public.admin_list_webhook_endpoints(text, text, boolean, integer, integer) to service_role;

commit;
