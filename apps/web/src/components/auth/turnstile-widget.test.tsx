import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { TurnstileWidget } from "./turnstile-widget";

afterEach(() => {
  vi.unstubAllEnvs();
  delete window.turnstile;
});

describe("TurnstileWidget", () => {
  it("renders nothing until a site key is configured, so signup keeps working without one", () => {
    vi.stubEnv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", "");
    const { container } = render(<TurnstileWidget />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the Cloudflare widget with the site key and resets it after each submit", async () => {
    vi.stubEnv("NEXT_PUBLIC_TURNSTILE_SITE_KEY", "site-key-123");
    const api = {
      render: vi.fn<(container: HTMLElement, options: Record<string, unknown>) => string>(() => "widget-1"),
      reset: vi.fn(),
      remove: vi.fn(),
    };
    window.turnstile = api;

    const { rerender } = render(<TurnstileWidget resetKey={null} />);
    await vi.waitFor(() => expect(api.render).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("turnstile-widget")).toBeInTheDocument();
    expect(api.render.mock.calls[0][1]).toEqual(expect.objectContaining({ sitekey: "site-key-123", action: "signup" }));

    rerender(<TurnstileWidget resetKey={{ errors: {} }} />);
    expect(api.reset).toHaveBeenCalledWith("widget-1");
  });
});
