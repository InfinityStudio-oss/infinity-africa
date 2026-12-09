import { describe, expect, it } from "vitest";

import { UserRole } from "@/lib/portal/roles";

import { parsePortalRole } from "./role-preference";

describe("parsePortalRole", () => {
  it("accepts every real role", () => {
    for (const role of Object.values(UserRole)) expect(parsePortalRole(role)).toBe(role);
  });

  it("rejects anything else, so a hand-edited cookie falls back to the default view", () => {
    expect(parsePortalRole("SUPER_USER_PLEASE")).toBeNull();
    expect(parsePortalRole("")).toBeNull();
    expect(parsePortalRole(undefined)).toBeNull();
    expect(parsePortalRole(null)).toBeNull();
  });
});
