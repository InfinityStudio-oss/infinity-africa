-- Who may execute the functions in public.
--
-- Earlier migrations revoked EXECUTE "from public" on several of these.
-- That does not remove hosted Supabase's grants, which go to anon and
-- authenticated directly through default privileges, so those roles kept
-- EXECUTE on, among others, these SECURITY DEFINER functions:
--
--   current_user_has_merchant_access, current_user_is_super_admin,
--   current_user_merchant_role            identity helpers used by RLS
--   assert_payout_key_allowed, assert_payout_reversal_valid,
--   collections_recovery_reference_sync   trigger functions
--
-- Being precise about the exposure: the identity helpers read auth.uid()
-- and answer only about the caller, and trigger functions cannot be
-- invoked directly as RPCs. Neither is a confirmed bypass. The financial
-- RPCs (post_ledger_entries, authorize_payout, finalize_withdrawal_limits,
-- ...) were already revoked from anon/authenticated by their migrations;
-- this re-states that for every function, so a function that missed it,
-- or a future one, is not callable from a browser.
--
-- After this migration:
--   * authenticated keeps EXECUTE on the three identity helpers only.
--     RLS policies call them with the querying role's privileges, and the
--     web app's two direct reads (platform_admins, merchant_users) are
--     evaluated through them. Without this grant those reads would fail.
--   * anon and PUBLIC execute nothing in public.
--   * service_role keeps EXECUTE on everything (unchanged).
--   * Functions that belong to an extension (pg_trgm) are left alone.
--
-- Trigger functions still fire: EXECUTE on a trigger function is checked
-- when the trigger is created, not each time it fires.
--
-- Safe to re-run. Catalog-only.

do $$
declare
  r record;
begin
  for r in
    select p.oid::regprocedure as fn
    from pg_proc p
    join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public'
      and p.prokind in ('f', 'p')
      and not exists (
        select 1 from pg_depend d
        where d.classid = 'pg_proc'::regclass and d.objid = p.oid and d.deptype = 'e'
      )
  loop
    execute format('revoke execute on function %s from public, anon, authenticated', r.fn);
    execute format('grant execute on function %s to service_role', r.fn);
  end loop;
end $$;

grant execute on function public.current_user_has_merchant_access(uuid) to authenticated;
grant execute on function public.current_user_is_super_admin() to authenticated;
grant execute on function public.current_user_merchant_role(uuid) to authenticated;

-- New functions. Supabase's grants to anon and authenticated are
-- per-schema default privileges, and these revokes remove them, so a
-- function a later migration creates in public is not granted to either
-- role directly.
--
-- What this CANNOT do: PUBLIC's EXECUTE on new functions is Postgres's
-- built-in global default, and a per-schema ALTER DEFAULT PRIVILEGES only
-- adds to global defaults, never removes from them. A new function is
-- therefore still executable by anon and authenticated through PUBLIC
-- until its own migration says
--   revoke execute on function ... from public, anon, authenticated;
-- as the financial RPCs already do. Changing the global default instead
-- would also apply to functions created by `create extension` in every
-- schema, which is the riskier change; it is deliberately not made here.
-- tests/test_client_role_privileges_postgres.py fails if any function in
-- public is executable by anon, so a migration that forgets is caught.
alter default privileges for role postgres in schema public
  revoke execute on functions from anon, authenticated;
alter default privileges for role postgres in schema public
  grant execute on functions to service_role;

-- Re-pin the three trigger functions 20261020090000 pinned. A production
-- review on 2026-12-06 reported them unpinned, which would mean that
-- migration is missing there; this repeats it so the end state does not
-- depend on that. ALTER ... SET does not touch the bodies, and is
-- idempotent.
alter function public.set_updated_at() set search_path = pg_catalog, public, pg_temp;
alter function public.forbid_mutation() set search_path = pg_catalog, public, pg_temp;
alter function public.enforce_ledger_balance() set search_path = pg_catalog, public, pg_temp;

-- Post-apply checks:
--
-- (a) SECURITY DEFINER functions a client role may execute. Expect the
--     three identity helpers, for authenticated only.
--   select p.proname, a.grantee::regrole
--   from pg_proc p join pg_namespace n on n.oid = p.pronamespace and n.nspname = 'public'
--   cross join lateral aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
--   where p.prosecdef and a.privilege_type = 'EXECUTE'
--     and (a.grantee = 0 or a.grantee::regrole::text in ('anon', 'authenticated'));
--
-- (b) Functions without a pinned search_path (expect none outside
--     extension-owned functions).
