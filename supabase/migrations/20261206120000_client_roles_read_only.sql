-- Client roles (anon, authenticated) keep only the table access the apps
-- actually use. Every write already goes through apps/api as service_role.
--
-- What the clients use, established from source on 2026-12-06:
--
--   apps/web   - SELECT platform_admins  (lib/supabase/protected-route.ts,
--                                         lib/auth/actions.ts)
--              - SELECT merchant_users   (lib/supabase/protected-route.ts)
--              - Supabase Auth.
--   apps/mobile - Supabase Auth only.
--   apps/api   - service_role for every table read and write.
--
-- No client inserts, updates, deletes, calls an RPC, uses Storage or
-- subscribes to Realtime. `anon` reads nothing: the last anonymous read
-- policies were dropped in 20261129070000.
--
-- What hosted Supabase had granted on top of that, and what this removes:
--
--   * ALL privileges on every public table to anon and authenticated,
--     including TRUNCATE, TRIGGER and REFERENCES (and MAINTAIN on
--     Postgres 17). RLS does not apply to TRUNCATE at all.
--   * Write grants that, together with these policies, let a merchant's
--     own browser session change what the API refuses to:
--       merchants  "merchant admins can update their own merchant"
--                  (status, kyc_status, api_access_suspended, pricing...)
--       api_keys   "merchant admins and developers can manage their api keys"
--       merchant_users "merchant admins can manage their team"
--     and super-admin ALL policies on ledger_accounts and
--     settlement_accounts that skip the API's MFA check and audit log.
--   * Read access, under RLS, to secret material: merchants.webhook_secret,
--     api_keys.hashed_key, OTP hashes, checkout payment tokens.
--
-- A grant is not by itself an exploit: PostgREST exposes no TRUNCATE.
-- These privileges are removed because nothing legitimate uses them and
-- each one is a way for a future policy or function mistake to matter.
--
-- Safe to re-run. Catalog-only: no rows are read or rewritten.

-- 1. Nothing for anon or authenticated on public tables, views or
--    sequences. Revoking a table privilege also revokes the matching
--    column privileges.
revoke all on all tables in schema public from anon, authenticated, public;
revoke all on all sequences in schema public from anon, authenticated, public;

-- 2. The two reads the web app makes, under their existing RLS policies.
grant select on table public.platform_admins to authenticated;
grant select on table public.merchant_users to authenticated;

-- 3. Write policies on the sensitive tables. With the grants gone they
--    are already inert; dropping them means a future blanket re-grant
--    cannot quietly bring the write paths back.
drop policy if exists "merchant admins can update their own merchant" on public.merchants;
drop policy if exists "super admins can update any merchant" on public.merchants;
drop policy if exists "merchant admins and developers can manage their api keys" on public.api_keys;
drop policy if exists "merchant admins can manage their team" on public.merchant_users;
drop policy if exists "super admins can manage all merchant memberships" on public.merchant_users;
drop policy if exists "super admins can manage ledger accounts" on public.ledger_accounts;
drop policy if exists "super admins can manage settlement accounts" on public.settlement_accounts;

-- The read halves of the merchant_users policies dropped above, so a
-- merchant admin's or super admin's view of a team is unchanged if SELECT
-- is ever needed beyond the user's own rows.
drop policy if exists "merchant admins can view their team" on public.merchant_users;
create policy "merchant admins can view their team"
  on public.merchant_users for select
  using (public.current_user_merchant_role(merchant_id) = 'MERCHANT_ADMIN');

drop policy if exists "super admins can view all merchant memberships" on public.merchant_users;
create policy "super admins can view all merchant memberships"
  on public.merchant_users for select
  using ((select public.current_user_is_super_admin()));

-- 4. Future objects. Hosted Supabase's default privileges grant ALL on
--    every new table to anon and authenticated, so without this the next
--    migration would put the grants back. Applies to objects created by
--    `postgres`, the role migrations run as. Objects created by any other
--    role (e.g. supabase_admin) are not covered; see the PR notes.
alter default privileges for role postgres in schema public
  revoke all on tables from anon, authenticated;
alter default privileges for role postgres in schema public
  revoke all on sequences from anon, authenticated;

-- Post-apply check (expect exactly two rows: authenticated SELECT on
-- merchant_users and platform_admins):
--
--   select c.relname, coalesce(nullif(g.grantee::regrole::text, '-'), 'PUBLIC') grantee, g.privilege_type
--   from pg_class c
--   join pg_namespace n on n.oid = c.relnamespace and n.nspname = 'public'
--   cross join lateral aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) g
--   where c.relkind in ('r', 'p', 'v', 'm', 'S')
--     and (g.grantee = 0 or g.grantee::regrole::text in ('anon', 'authenticated'))
--   order by 1, 2, 3;
