-- Payment recovery references.
--
-- A customer pays for internet, automatic activation fails, and they type
-- a 10-character reference into their billing provider's captive portal.
-- The billing provider's backend looks the payment up with its own
-- merchant API key (GET /v1/collections/recovery/{recovery_reference})
-- and recovers the service originally bought. This migration gives every
-- NEW payment attempt such a reference. See
-- docs/PAYMENT_RECOVERY_REFERENCE_PARTNER_GUIDE.md.
--
-- Forward-only and additive:
--   * one new table, payment_recovery_references, whose primary key is
--     the one place uniqueness is enforced - across checkout orders,
--     sandbox collections and the older push routes alike;
--   * a nullable recovery_reference column on checkout_orders (unique:
--     the attempt Selcom sees) and on collections (a copy, kept equal to
--     its checkout order's value by a trigger);
--   * 'preparing' added to checkout_orders.status, so the order and its
--     reference are written BEFORE Selcom is called.
--
-- Historical rows keep recovery_reference = NULL. Nothing is backfilled:
-- those payments' SMS receipts never carried a reference, and inventing
-- one now would describe something that did not happen.

-- 1. The registry ------------------------------------------------------------

create table public.payment_recovery_references (
  recovery_reference text primary key
    check (recovery_reference ~ '^[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{10}$'),
  merchant_id uuid not null references public.merchants (id) on delete cascade,
  environment text not null check (environment in ('sandbox', 'live')),
  created_at timestamptz not null default now()
);

comment on table public.payment_recovery_references is
  'One row per issued payment recovery reference. The primary key is what makes a reference unique across every kind of payment attempt; reserving one is an insert here, retried with a fresh value on a collision, always before any provider call.';

create index payment_recovery_references_merchant_idx
  on public.payment_recovery_references (merchant_id, environment);

alter table public.payment_recovery_references enable row level security;
revoke all on table public.payment_recovery_references from anon;
revoke all on table public.payment_recovery_references from authenticated;
grant select, insert on table public.payment_recovery_references to service_role;

-- 2. checkout_orders: the canonical copy for a Selcom Checkout attempt -------

alter table public.checkout_orders
  add column recovery_reference text
    references public.payment_recovery_references (recovery_reference);

create unique index checkout_orders_recovery_reference_key
  on public.checkout_orders (recovery_reference)
  where recovery_reference is not null;

comment on column public.checkout_orders.recovery_reference is
  'Payment recovery reference for this attempt. Reserved and written while the order is still ''preparing'', before Selcom is called, and never changed afterwards. NULL on orders created before this column existed.';

-- The original constraint was declared inline, so it carries Postgres'
-- default name. Widened by exactly one value; every existing row already
-- satisfies the new one.
alter table public.checkout_orders drop constraint if exists checkout_orders_status_check;
alter table public.checkout_orders
  add constraint checkout_orders_status_check
  check (status in ('preparing', 'created', 'completed', 'failed', 'cancelled', 'expired'));

create or replace function public.checkout_orders_recovery_reference_immutable()
returns trigger
language plpgsql
set search_path = public
as $$
begin
  if old.recovery_reference is not null
     and new.recovery_reference is distinct from old.recovery_reference then
    raise exception 'checkout_orders.recovery_reference is immutable once set'
      using errcode = 'P0001';
  end if;
  return new;
end;
$$;

create trigger checkout_orders_recovery_reference_immutable
  before update of recovery_reference on public.checkout_orders
  for each row execute function public.checkout_orders_recovery_reference_immutable();

-- 3. collections: a copy, never an independent value -------------------------

alter table public.collections
  add column recovery_reference text
    references public.payment_recovery_references (recovery_reference);

-- Not unique: one checkout order can sit behind more than one collection
-- (a failed push and a later retry on the same payment-link order), and
-- they share the attempt's reference by design.
create index collections_recovery_reference_idx
  on public.collections (merchant_id, environment, recovery_reference)
  where recovery_reference is not null;

comment on column public.collections.recovery_reference is
  'Copy of the payment attempt''s recovery reference. For a collection with a checkout order, the trigger collections_recovery_reference_sync sets it from that order, whatever the application sent. NULL on collections created before this column existed.';

-- Keeps the copy equal to the source, so the two can never disagree:
--   * with a checkout order: always the order's value (NULL for an old
--     order with none - never invented);
--   * without one (sandbox, the older push routes): the reserved value
--     the application wrote at insert;
--   * once set, never changed - including when checkout_order_id is set
--     to NULL by the foreign key's ON DELETE SET NULL.
-- security definer so the value read is the real one regardless of the
-- caller's row-level security.
create or replace function public.collections_recovery_reference_sync()
returns trigger
language plpgsql
security definer
set search_path = public
as $$
declare
  v_order_reference text;
begin
  if tg_op = 'UPDATE' and old.recovery_reference is not null then
    if new.recovery_reference is not null
       and new.recovery_reference is distinct from old.recovery_reference then
      raise exception 'collections.recovery_reference is immutable once set'
        using errcode = 'P0001';
    end if;
    new.recovery_reference := old.recovery_reference;
    return new;
  end if;

  if new.checkout_order_id is not null then
    select recovery_reference into v_order_reference
      from public.checkout_orders
     where id = new.checkout_order_id;
    new.recovery_reference := v_order_reference;
  end if;
  return new;
end;
$$;

revoke all on function public.collections_recovery_reference_sync() from public;
revoke all on function public.checkout_orders_recovery_reference_immutable() from public;

create trigger collections_recovery_reference_sync
  before insert or update of recovery_reference, checkout_order_id on public.collections
  for each row execute function public.collections_recovery_reference_sync();
