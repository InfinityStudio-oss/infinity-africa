import "@testing-library/jest-dom/vitest";
import { vi } from "vitest";

// next/font is a compile-time transform in the Next build; vitest does not
// run it, so a real call throws. Each loader returns its `variable` option
// as the class name, which is all the components use and lets tests
// assert which font a shell applies.
vi.mock("next/font/google", () => {
  const loader = (options?: { variable?: string }) => ({
    className: "",
    variable: options?.variable ?? "",
    style: { fontFamily: "" },
  });
  return { Inter: loader, JetBrains_Mono: loader, Plus_Jakarta_Sans: loader };
});
