-- Infinity AI Knowledge: facts a business gives InfinityPay AI.
--
-- WHAT THIS IS FOR. A merchant writes short entries about their own
-- business (opening hours, support contacts, payment instructions, FAQs)
-- so InfinityPay AI can answer their team's questions about them. The AI
-- reads them through a read-only tool scoped to the caller's own
-- merchant; it cannot write here. Entries are written only through the
-- API, by the business's own admins.
--
-- WHAT THIS ADDS
--
--   public.ai_knowledge_entries - one row per entry: type, title, content,
--   whether customers may see it, and who created it when. Content is
--   free text the merchant chose to share; it is data for the assistant,
--   never instructions to it. `customer_visible` is stored for a future
--   customer-facing assistant; nothing customer-facing reads it today.
--
-- LIMITS. Title 1-120 characters, content 1-2000. The API also caps a
-- business at 50 entries.
--
-- SECURITY
--   - RLS on, no policies: anon and authenticated read and write nothing.
--     The API reaches the table with the service role, behind
--     require_own_merchant_role (merchant id from the caller's own
--     membership, never from the request).
--   - Audit rows for create and delete record the entry id and type only,
--     never the title or content.
--
-- ROLLBACK: drop the table. Nothing else references it.

begin;

create table if not exists public.ai_knowledge_entries (
  id uuid primary key default gen_random_uuid(),
  merchant_id uuid not null references public.merchants (id) on delete cascade,

  entry_type text not null
    check (entry_type in ('operating_hours', 'support_contact', 'payment_instructions', 'faq', 'policy', 'other')),
  title text not null check (char_length(btrim(title)) between 1 and 120),
  content text not null check (char_length(btrim(content)) between 1 and 2000),
  customer_visible boolean not null default true,

  created_by uuid references auth.users (id) on delete set null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

comment on table public.ai_knowledge_entries is
  'Facts a business gives InfinityPay AI about itself (hours, contacts, payment instructions, FAQs). Read by the AI through a read-only tool scoped to the caller''s own merchant. Data, never instructions.';
comment on column public.ai_knowledge_entries.customer_visible is
  'Whether a future customer-facing assistant may use this entry. Nothing customer-facing reads it yet.';

create index if not exists ai_knowledge_entries_merchant_created_idx
  on public.ai_knowledge_entries (merchant_id, created_at desc);

drop trigger if exists ai_knowledge_entries_set_updated_at on public.ai_knowledge_entries;
create trigger ai_knowledge_entries_set_updated_at
  before update on public.ai_knowledge_entries
  for each row execute function public.set_updated_at();

alter table public.ai_knowledge_entries enable row level security;

revoke all on table public.ai_knowledge_entries from anon;
revoke all on table public.ai_knowledge_entries from authenticated;

commit;
