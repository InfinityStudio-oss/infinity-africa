/**
 * Text styling shared by the Super Admin and merchant portal sidebars, so
 * the two cannot drift apart again. Typography only: layout, colours of
 * the active highlight, icons and behaviour stay in each sidebar.
 *
 * Inter throughout (the project's one text face, loaded in app/layout.tsx).
 *
 * Section headings: small uppercase with a little tracking, in a muted
 * tint. text-sidebar-text-muted at 75% composites to about #9eb6c2 on the
 * dark teal sidebar (#0b2738 → #071d2b), roughly 7:1. That's quieter than
 * the menu items but well above AA for 11px text. The portal's old
 * white/45 was about 3.9:1, under AA.
 *
 * Menu items: 14px medium on a 20px line, semibold when active. Bold read
 * heavier than the rest of the list and made the active label jump in
 * width; semibold still marks it alongside the highlight.
 */
export const SIDEBAR_NAV_TEXT = "antialiased";

export const SIDEBAR_SECTION_HEADING =
  "px-4 mb-2 text-[11px] font-semibold uppercase tracking-[0.08em] leading-4 text-sidebar-text-muted/75";

export const SIDEBAR_ITEM_TEXT = "text-sm leading-5 font-medium";

export const SIDEBAR_ITEM_TEXT_ACTIVE = "text-sm leading-5 font-semibold";
