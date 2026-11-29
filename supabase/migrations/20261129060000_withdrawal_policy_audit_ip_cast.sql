-- The withdrawal automation policy could not be saved at all.
--
-- Every attempt from the Super Admin portal failed with the same
-- unexplained "The automation policy could not be saved. Nothing was
-- changed.", and the policy row has been stuck since 2026-10-31.
--
-- The cause, from the PostgreSQL error the API logs since 8dc9276:
--
--   42804: column "ip_address" is of type inet but expression is of
--          type text
--
-- update_withdrawal_automation_policy (migration 20261031040000)
-- declares `p_ip text` and inserts it straight into
-- audit_logs.ip_address, which is `inet`. PostgreSQL coerces a string
-- *literal* to inet, because a literal starts out as type `unknown`,
-- but it will not implicitly coerce a value that is already typed
-- `text`. The insert needs an explicit cast.
--
-- This is a plan-time type check, not a value check, so it fired on
-- every call regardless of what the address was - including when it was
-- null. The whole function ran in one transaction, so the policy update
-- rolled back with it: "Nothing was changed" was accurate, which is why
-- nothing was ever half-written.
--
-- Nothing else is affected. This is the only function in the schema that
-- inserts into audit_logs from SQL; every other audit row is written
-- through PostgREST, which casts against the real column type.
--
-- Only the cast changes below. The body is otherwise identical to
-- 20261031040000, which remains the place to read for what this function
-- does and why it holds `for update` on the single policy row.

create or replace function public.update_withdrawal_automation_policy(
  p_enabled boolean,
  p_max_amount numeric,
  p_rolling_limit numeric,
  p_expected_version integer,
  p_actor_id uuid,
  p_correlation_id text,
  p_confirmed boolean,
  -- The deployment ceilings and permission, so the audit row can record
  -- what they made of this policy. A policy raised above a ceiling it can
  -- never exceed is a real source of confusion later, and the record
  -- should say what actually took effect rather than only what was asked
  -- for. They are recorded, never enforced here - enforcement lives in
  -- finalize_withdrawal_limits, at the moment a payout is authorised.
  p_deployment_allows boolean default false,
  p_deployment_max numeric default 0,
  p_deployment_rolling numeric default 0,
  p_ip text default null,
  p_user_agent text default null
)
returns jsonb
language plpgsql
security definer
set search_path = public
as $$
declare
  v_before public.withdrawal_automation_policy;
  v_after public.withdrawal_automation_policy;
begin
  -- `for update`, so the version check below and the write that follows
  -- it are one decision. Without this, two administrators can both read
  -- version 7, both pass the check, and the second silently replaces the
  -- first.
  select * into v_before
  from public.withdrawal_automation_policy
  where id = true
  for update;

  if not found then
    return jsonb_build_object('outcome', 'unavailable');
  end if;

  if v_before.version is distinct from p_expected_version then
    return jsonb_build_object(
      'outcome', 'conflict',
      'current_version', v_before.version,
      'current_enabled', v_before.enabled,
      'current_max_amount_tzs', v_before.max_amount_tzs::text,
      'current_rolling_24h_limit_tzs', v_before.merchant_rolling_24h_limit_tzs::text
    );
  end if;

  update public.withdrawal_automation_policy
    set enabled = p_enabled,
        max_amount_tzs = p_max_amount,
        merchant_rolling_24h_limit_tzs = p_rolling_limit,
        version = v_before.version + 1,
        updated_at = now(),
        -- Server-derived. The caller passes the id it authenticated, and
        -- the API never takes it from a request body.
        updated_by = p_actor_id
    where id = true
    returning * into v_after;

  -- Same transaction as the update above. If this insert fails - a
  -- constraint, a foreign key, a disk error - the policy change goes with
  -- it, and the administrator is told it did not happen, which will be
  -- true. Before and after are read from the row this transaction locked,
  -- so they cannot describe some other change.
  insert into public.audit_logs (
    actor_id, actor_type, action, resource_type, resource_id, ip_address, user_agent, metadata
  ) values (
    p_actor_id,
    'user',
    'withdrawal_automation_policy.updated',
    'withdrawal_automation_policy',
    null,
    -- The cast this function was missing: p_ip is text, the column is inet.
    p_ip::inet,
    p_user_agent,
    jsonb_build_object(
      'correlation_id', p_correlation_id,
      'confirmed', p_confirmed,
      'previous', jsonb_build_object(
        'version', v_before.version,
        'enabled', v_before.enabled,
        'max_amount_tzs', v_before.max_amount_tzs::text,
        'merchant_rolling_24h_limit_tzs', v_before.merchant_rolling_24h_limit_tzs::text,
        'automation_active', (p_deployment_allows and v_before.enabled)
      ),
      'new', jsonb_build_object(
        'version', v_after.version,
        'enabled', v_after.enabled,
        'max_amount_tzs', v_after.max_amount_tzs::text,
        'merchant_rolling_24h_limit_tzs', v_after.merchant_rolling_24h_limit_tzs::text,
        'automation_active', (p_deployment_allows and v_after.enabled)
      ),
      'effective', jsonb_build_object(
        'max_amount_tzs', least(p_deployment_max, v_after.max_amount_tzs)::text,
        'rolling_24h_limit_tzs', least(p_deployment_rolling, v_after.merchant_rolling_24h_limit_tzs)::text
      )
    )
  );

  return jsonb_build_object(
    'outcome', 'ok',
    'version', v_after.version,
    'enabled', v_after.enabled,
    'max_amount_tzs', v_after.max_amount_tzs::text,
    'merchant_rolling_24h_limit_tzs', v_after.merchant_rolling_24h_limit_tzs::text,
    'updated_at', v_after.updated_at,
    'previous_version', v_before.version,
    'previous_enabled', v_before.enabled
  );
end;
$$;
