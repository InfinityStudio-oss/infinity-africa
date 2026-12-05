-- Mixx by Yas manual-USSD fallback: one open token order per payment link.
--
-- Below TZS 1,000 Mixx by Yas refuses a push, so an opted-in payment gets a
-- Selcom Checkout order and the customer pays it by dialling a shortcode and
-- entering the order's payment_token (app/services/manual_ussd.py).
--
-- A token is payable for as long as Selcom keeps the order open, so two
-- open token orders for one payment link means a customer can pay the same
-- purchase twice - one tab each, or a refresh racing a click. The
-- application already reuses an open order, but a read-then-insert cannot
-- stop two requests that arrive together. This index can: the losing
-- insert fails while the order is still `preparing`, before Selcom is
-- called, so the loser never creates a provider order at all.
--
-- Additive and forward-only:
--   * payment_route is nullable. Every existing row, and every order other
--     routes create, keeps NULL and is untouched by the index.
--   * The index is partial on payment_route = 'manual_ussd', which no
--     existing row has, so it builds instantly and cannot fail on old data.
-- No RLS or grant changes: checkout_orders keeps its existing policies.

alter table public.checkout_orders
  add column payment_route text
    check (payment_route is null or payment_route in ('manual_ussd'));

comment on column public.checkout_orders.payment_route is
  'Why this order exists beyond a plain checkout. ''manual_ussd'' = a Mixx by Yas payment below the push minimum, paid by the customer entering this order''s payment_token over USSD; no push is ever sent for it. NULL for every other order.';

-- At most one open manual-USSD order per payment link. "Open" is the two
-- statuses in which the order may still be paid: being prepared (Selcom
-- may already know it) and created. completed/failed/cancelled/expired
-- release the slot.
create unique index checkout_orders_one_open_manual_ussd_per_link
  on public.checkout_orders (payment_link_id)
  where payment_route = 'manual_ussd'
    and payment_link_id is not null
    and status in ('preparing', 'created');
