-- One transaction for the end of a payout.
--
-- Until now settling or releasing a payout was four separate requests
-- from apps/api (app/services/payout_dispatch.py):
--
--   1. compare-and-set the payout to successful/failed
--   2. post the ledger entries            (post_ledger_entries RPC)
--   3. mark the parent transaction
--   4. queue the merchant's webhook       (failure logged and ignored)
--
-- A failure or a crash after (1) left a terminal payout with no ledger
-- posting. Nothing retries a terminal payout, so the reserve was never
-- consumed or released and the merchant's funds stayed held, and a lost
-- (4) meant the merchant was never told.
--
-- finalize_payout does all four, or none, in one database transaction:
--
--   * locks the payout row and re-reads it; a payout no longer in the
--     status the caller saw is reported back as not applied, so duplicate,
--     stale and concurrent outcomes post nothing;
--   * accepts only processing/needs_reconciliation -> successful/failed;
--   * checks the entries hang off this payout's own parent transaction,
--     debit exactly total_debit from this merchant's own payout_reserved
--     account for this environment and currency, and balance;
--   * posts them through post_ledger_entries (balance checks unchanged);
--   * updates the parent transaction and the payout;
--   * writes the webhook outbox row with the same rules as
--     app/services/webhooks.py::enqueue_webhook_event.
--
-- It makes no HTTP or provider call. The provider has already answered
-- before this runs; an unknown outcome never reaches it, so the funds
-- stay reserved.
--
-- Executable by service_role only.

create or replace function public.finalize_payout(
  p_payout_id uuid,
  p_expected_status text,
  p_outcome text,
  p_payout_changes jsonb,
  p_entries jsonb,
  p_event_name text,
  p_event_payload jsonb
)
returns jsonb
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_payout public.payouts;
  v_transaction_id uuid;
  v_transaction_count integer;
  v_reserved_id uuid;
  v_entry jsonb;
  v_debits numeric(18, 2) := 0;
  v_credits numeric(18, 2) := 0;
  v_reserved_debit numeric(18, 2) := 0;
  v_merchant record;
  v_webhook text;
  v_webhook_event_id uuid;
begin
  if p_outcome not in ('successful', 'failed') then
    raise exception 'finalize_payout: outcome must be successful or failed, not %', p_outcome;
  end if;
  if p_expected_status not in ('processing', 'needs_reconciliation') then
    raise exception 'finalize_payout: cannot finalize from %', p_expected_status;
  end if;
  if jsonb_typeof(p_entries) is distinct from 'array' or jsonb_array_length(p_entries) = 0 then
    raise exception 'finalize_payout: no ledger entries';
  end if;

  select * into v_payout from public.payouts where id = p_payout_id for update;
  if not found then
    raise exception 'finalize_payout: payout % not found', p_payout_id;
  end if;

  -- Someone else finalized it, or it moved on, between the caller's read
  -- and now. Report it; post nothing.
  if v_payout.status <> p_expected_status then
    return jsonb_build_object('applied', false, 'status', v_payout.status);
  end if;

  select count(*), min(id::text)::uuid into v_transaction_count, v_transaction_id
  from public.transactions where payout_id = p_payout_id;
  if v_transaction_count <> 1 then
    raise exception 'finalize_payout: payout % has % parent transactions, expected 1',
      p_payout_id, v_transaction_count;
  end if;
  perform 1 from public.transactions where id = v_transaction_id for update;

  select id into v_reserved_id
  from public.ledger_accounts
  where merchant_id = v_payout.merchant_id
    and purpose = 'payout_reserved'
    and environment = v_payout.environment
    and currency = v_payout.currency;
  if v_reserved_id is null then
    raise exception 'finalize_payout: no payout_reserved account for payout %', p_payout_id;
  end if;

  for v_entry in select * from jsonb_array_elements(p_entries)
  loop
    if (v_entry ->> 'transaction_id')::uuid is distinct from v_transaction_id then
      raise exception 'finalize_payout: entry is not on the payout''s parent transaction';
    end if;
    if coalesce(v_entry ->> 'currency', '') <> v_payout.currency then
      raise exception 'finalize_payout: entry currency % does not match payout currency %',
        v_entry ->> 'currency', v_payout.currency;
    end if;
    if (v_entry ->> 'amount')::numeric <= 0 then
      raise exception 'finalize_payout: entry amount must be positive';
    end if;
    if v_entry ->> 'direction' = 'debit' then
      v_debits := v_debits + (v_entry ->> 'amount')::numeric;
      if (v_entry ->> 'ledger_account_id')::uuid = v_reserved_id then
        v_reserved_debit := v_reserved_debit + (v_entry ->> 'amount')::numeric;
      else
        raise exception 'finalize_payout: a payout may only debit its own reserve';
      end if;
    elsif v_entry ->> 'direction' = 'credit' then
      v_credits := v_credits + (v_entry ->> 'amount')::numeric;
    else
      raise exception 'finalize_payout: unknown direction %', v_entry ->> 'direction';
    end if;
  end loop;

  if v_debits <> v_credits then
    raise exception 'finalize_payout: entries do not balance (% <> %)', v_debits, v_credits;
  end if;
  if v_reserved_debit <> v_payout.total_debit then
    raise exception 'finalize_payout: reserve debit % does not equal total_debit %',
      v_reserved_debit, v_payout.total_debit;
  end if;

  perform public.post_ledger_entries(p_entries);

  update public.transactions
  set status = case when p_outcome = 'successful' then 'successful' else 'failed' end
  where id = v_transaction_id;

  update public.payouts
  set status = p_outcome,
      provider_transid = case when p_payout_changes ? 'provider_transid'
                              then p_payout_changes ->> 'provider_transid' else provider_transid end,
      provider_raw_response = case when p_payout_changes ? 'provider_raw_response'
                                   then p_payout_changes -> 'provider_raw_response' else provider_raw_response end,
      failure_code = case when p_payout_changes ? 'failure_code'
                          then p_payout_changes ->> 'failure_code' else failure_code end,
      failure_reason = case when p_payout_changes ? 'failure_reason'
                            then p_payout_changes ->> 'failure_reason' else failure_reason end,
      completed_at = now(),
      next_check_at = null,
      updated_at = now()
  where id = p_payout_id
  returning * into v_payout;

  -- The outbox row, in the same transaction as the money. Same rules as
  -- enqueue_webhook_event: no URL, or a subscription that excludes the
  -- event, means nothing to send - reported back so the caller can log it.
  select webhook_url, webhook_subscribed_events, merchant_code
  into v_merchant
  from public.merchants where id = v_payout.merchant_id;

  if v_merchant.webhook_url is null or btrim(v_merchant.webhook_url) = '' then
    v_webhook := 'no_webhook_url';
  elsif coalesce(cardinality(v_merchant.webhook_subscribed_events), 0) > 0
        and not (p_event_name = any (v_merchant.webhook_subscribed_events)) then
    v_webhook := 'not_subscribed';
  else
    insert into public.webhook_events (merchant_id, event_name, payload, target_url, status, attempts)
    values (
      v_payout.merchant_id,
      p_event_name,
      jsonb_build_object('event', p_event_name, 'merchant_code', v_merchant.merchant_code)
        || coalesce(p_event_payload, '{}'::jsonb)
        || jsonb_build_object('status', v_payout.status,
                              'failure_code', v_payout.failure_code,
                              'failure_reason', v_payout.failure_reason),
      v_merchant.webhook_url,
      'pending',
      0
    )
    returning id into v_webhook_event_id;
    v_webhook := 'queued';
  end if;

  return jsonb_build_object(
    'applied', true,
    'status', v_payout.status,
    'transaction_id', v_transaction_id,
    'webhook', v_webhook,
    'webhook_event_id', v_webhook_event_id,
    'payout', to_jsonb(v_payout)
  );
end;
$$;

revoke execute on function public.finalize_payout(uuid, text, text, jsonb, jsonb, text, jsonb)
  from public, anon, authenticated;
grant execute on function public.finalize_payout(uuid, text, text, jsonb, jsonb, text, jsonb)
  to service_role;
