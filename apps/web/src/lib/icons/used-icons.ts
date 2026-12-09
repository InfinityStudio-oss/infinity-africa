/**
 * Every Material Symbols icon the web app can render.
 *
 * The icon font is requested with `icon_names=` set to exactly this list,
 * so Google serves only these glyphs instead of all ~3,800. Measured
 * 2026-12-09 with the same axes (wght 100..700, FILL 0..1): 1,120 KB for
 * the full font, 47 KB for this subset.
 *
 * Why it matters: until the font arrives the icons are hidden
 * (.icons-pending, see app/layout.tsx), and after 5 seconds the guard
 * gives up and shows them - which, for a ligature font, means each icon's
 * NAME printed as words over the UI ("dashboard", "help_outline"). On a
 * slow connection a 1.1 MB font routinely took longer than that.
 *
 * Adding an icon? Add its name here, keeping the list sorted (Google
 * rejects an unsorted icon_names). icon-font.test.ts fails if code uses
 * an icon that is missing from this list, because a missing one renders
 * as its name. Names must be real Material Symbols names:
 * https://fonts.google.com/icons
 */
export const USED_ICON_NAMES = [
  "account_balance", "account_balance_wallet", "add", "add_circle", "add_link",
  "admin_panel_settings", "alternate_email", "announcement", "api", "arrow_back", "arrow_forward", "arrow_upward",
  "assignment_ind", "auto_awesome", "badge", "balance", "bar_chart", "battery_full", "block",
  "bolt", "business", "call", "cancel", "card_giftcard", "check", "check_circle", "checklist",
  "chevron_left", "chevron_right", "close", "code", "collections", "confirmation_number",
  "contact_page", "contact_phone", "content_copy", "cookie", "dashboard", "delete", "description",
  "details", "dns", "docs", "done", "download", "draft", "drafts", "edit", "email", "error",
  "event", "expand_less", "expand_more", "fact_check", "flag", "forward_to_inbox", "gavel",
  "gpp_maybe", "group", "group_add", "groups", "headset_mic", "help", "help_outline", "history",
  "history_toggle_off", "host", "hourglass_empty", "hourglass_top", "http", "https", "hub",
  "image", "info", "javascript", "key", "label", "language", "link", "list_alt", "location_on",
  "lock", "logout", "mail", "manage_accounts", "mark_email_unread", "menu", "menu_book", "message",
  "monetization_on", "monitor_heart", "monitoring", "note", "notes", "notifications",
  "open_in_new", "outbound", "overview", "paid", "password", "pause", "payments", "pending",
  "person", "person_add", "phone", "phone_iphone", "picture_as_pdf", "pin", "portrait", "priority",
  "priority_high", "progress_activity", "public", "qr_code", "qr_code_scanner", "radio", "receipt",
  "receipt_long", "refresh", "repeat", "request_quote", "restart_alt", "rocket_launch", "savings",
  "schedule", "science", "search", "security", "sell", "send", "send_money", "settings", "shield",
  "shield_lock", "signal_cellular_alt", "signature", "smartphone", "sms", "source",
  "space_dashboard", "speed", "store", "storefront", "support_agent", "switch", "sync_problem",
  "tab", "task_alt", "terminal", "today", "token", "touch_app", "translate", "trending_up", "verified",
  "verified_user", "visibility", "vpn_key", "warning", "web", "webhook", "workspace_premium",
] as const;

/** The Google Fonts stylesheet for the icon font, subset to USED_ICON_NAMES.
 * display=block on purpose - see the comment at the <link> in app/layout.tsx. */
export const ICON_FONT_STYLESHEET =
  "https://fonts.googleapis.com/css2?family=Material+Symbols+Outlined:wght,FILL@100..700,0..1" +
  `&icon_names=${USED_ICON_NAMES.join(",")}` +
  "&display=block";
