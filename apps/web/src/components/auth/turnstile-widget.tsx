"use client";

import { useEffect, useRef } from "react";

/**
 * Cloudflare Turnstile bot check for the public signup form.
 *
 * Added 2026-12-12 after bots used the signup to register strangers'
 * email addresses with spam in the name field. Usually invisible to a real
 * person; Cloudflare only shows a checkbox when it is unsure.
 *
 * Renders inside the <form>, where Turnstile adds a hidden input named
 * `cf-turnstile-response` carrying the token, so the server action reads
 * it from FormData like any other field. The API is what actually verifies
 * it (app/services/turnstile.py) - a bot calling the API directly never
 * runs this component.
 *
 * Renders nothing when NEXT_PUBLIC_TURNSTILE_SITE_KEY is not set, so the
 * form keeps working before the keys exist.
 *
 * A token is single-use, so the widget is reset whenever `resetKey`
 * changes - pass the form's action state, which changes on every submit.
 */

const SCRIPT_SRC = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";

type TurnstileApi = {
  render: (container: HTMLElement, options: Record<string, unknown>) => string;
  reset: (widgetId?: string) => void;
  remove: (widgetId?: string) => void;
};

declare global {
  interface Window {
    turnstile?: TurnstileApi;
  }
}

let scriptPromise: Promise<TurnstileApi> | null = null;

function loadTurnstile(): Promise<TurnstileApi> {
  if (window.turnstile) return Promise.resolve(window.turnstile);
  if (scriptPromise) return scriptPromise;
  scriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SCRIPT_SRC;
    script.async = true;
    script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error("turnstile missing")));
    script.onerror = () => {
      scriptPromise = null;
      reject(new Error("turnstile failed to load"));
    };
    document.head.appendChild(script);
  });
  return scriptPromise;
}

export function TurnstileWidget({ resetKey, action = "signup" }: { resetKey?: unknown; action?: string }) {
  const siteKey = process.env.NEXT_PUBLIC_TURNSTILE_SITE_KEY;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const widgetIdRef = useRef<string | null>(null);

  useEffect(() => {
    if (!siteKey || !containerRef.current) return;
    let cancelled = false;
    loadTurnstile()
      .then((turnstile) => {
        if (cancelled || !containerRef.current || widgetIdRef.current) return;
        widgetIdRef.current = turnstile.render(containerRef.current, { sitekey: siteKey, action });
      })
      .catch(() => {
        // Left empty on purpose: the API refuses the signup with a clear
        // "complete the security check" message, which is where the person
        // will see it.
      });
    return () => {
      cancelled = true;
      if (widgetIdRef.current && window.turnstile) window.turnstile.remove(widgetIdRef.current);
      widgetIdRef.current = null;
    };
  }, [siteKey, action]);

  useEffect(() => {
    if (resetKey === undefined || !widgetIdRef.current || !window.turnstile) return;
    window.turnstile.reset(widgetIdRef.current);
  }, [resetKey]);

  if (!siteKey) return null;
  return <div ref={containerRef} className="flex justify-center" data-testid="turnstile-widget" />;
}
