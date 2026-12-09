import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ACCENT_BOOT_SCRIPT, ACCENT_STORAGE_KEY } from "@/lib/accent";

import { AccentPicker } from "./accent-picker";

afterEach(() => {
  document.documentElement.removeAttribute("data-accent");
  localStorage.clear();
});

describe("AccentPicker", () => {
  it("defaults to Infinity Blue and applies and remembers a choice", () => {
    render(<AccentPicker />);
    expect(screen.getByRole("radio", { name: "Infinity Blue" })).toHaveAttribute("aria-checked", "true");

    fireEvent.click(screen.getByRole("radio", { name: "Violet" }));
    expect(document.documentElement.getAttribute("data-accent")).toBe("violet");
    expect(localStorage.getItem(ACCENT_STORAGE_KEY)).toBe("violet");
    expect(screen.getByRole("radio", { name: "Violet" })).toHaveAttribute("aria-checked", "true");

    fireEvent.click(screen.getByRole("radio", { name: "Infinity Blue" }));
    expect(document.documentElement.hasAttribute("data-accent")).toBe(false);
    expect(localStorage.getItem(ACCENT_STORAGE_KEY)).toBeNull();
  });

  it("shows a live preview drawn from the accent tokens", () => {
    render(<AccentPicker />);
    const preview = screen.getByTestId("accent-preview");
    expect(screen.getByText("Primary button")).toHaveClass("bg-primary-container");
    expect(screen.getByText("Active menu item")).toHaveClass("bg-sidebar-active-bg");
    expect(preview).toContainElement(screen.getByText("Link text"));
  });

  it("the early script applies only known accents", () => {
    localStorage.setItem(ACCENT_STORAGE_KEY, "teal");
    new Function(ACCENT_BOOT_SCRIPT)();
    expect(document.documentElement.getAttribute("data-accent")).toBe("teal");

    document.documentElement.removeAttribute("data-accent");
    localStorage.setItem(ACCENT_STORAGE_KEY, '" onload="alert(1)');
    new Function(ACCENT_BOOT_SCRIPT)();
    expect(document.documentElement.hasAttribute("data-accent")).toBe(false);
  });
});
