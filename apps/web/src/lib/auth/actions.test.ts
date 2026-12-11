import { beforeEach, describe, expect, it, vi } from "vitest";

// `actions.ts` transitively pulls in modules marked `import "server-only"`
// (mock-store / mock-session). That package throws outside a real RSC
// build; stub it so the unit under test can be imported in jsdom.
vi.mock("server-only", () => ({}));

// --- mocks -----------------------------------------------------------------

const signUp = vi.fn();
const signInWithPassword = vi.fn();
const resend = vi.fn();
const signOut = vi.fn();
const maybeSingle = vi.fn();

vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({
    auth: { signUp, signInWithPassword, resend, signOut },
    from: () => ({ select: () => ({ eq: () => ({ maybeSingle }) }) }),
  }),
}));

const isSupabaseConfigured = vi.fn();
vi.mock("./supabase-status", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./supabase-status")>();
  return { ...actual, isSupabaseConfigured: () => isSupabaseConfigured() };
});

const getOnboardingStatus = vi.fn();
const submitMerchantSignup = vi.fn();
class OnboardingApiError extends Error {
  code?: string;
  constructor(message: string, code?: string) {
    super(message);
    this.code = code;
  }
}
vi.mock("@/lib/onboarding/api", () => ({
  getOnboardingStatus: (...args: unknown[]) => getOnboardingStatus(...args),
  submitMerchantSignup: (...args: unknown[]) => submitMerchantSignup(...args),
  OnboardingApiError,
}));

const superAdminMfaRequired = vi.fn(() => false);
const getSuperAdminMfaState = vi.fn();
vi.mock("./super-admin-mfa", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./super-admin-mfa")>();
  return {
    ...actual,
    superAdminMfaRequired: () => superAdminMfaRequired(),
    getSuperAdminMfaState: (...args: unknown[]) => getSuperAdminMfaState(...args),
  };
});

vi.mock("next/headers", () => ({
  headers: async () => new Map([["host", "infinitypay.me"]]),
}));

class RedirectError extends Error {
  constructor(public location: string) {
    super(`NEXT_REDIRECT:${location}`);
  }
}
vi.mock("next/navigation", () => ({
  redirect: (location: string) => {
    throw new RedirectError(location);
  },
}));

// --- helpers -------------------------------------------------------------

function form(fields: Record<string, string>): FormData {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

const VALID_SIGNUP = {
  ownerName: "Amani Mushi",
  nidaNumber: "19900101-12345-12345-12",
  password: "Str0ng!pass",
  confirmPassword: "Str0ng!pass",
  businessName: "Amani Traders",
  businessCategory: "Retail",
  businessEmail: "hello@amanitraders.co.tz",
  businessPhone: "+255711222333",
  physicalAddress: "Mbezi",
  regionCity: "Dar es Salaam",
  servicesNeeded: "PAYMENT_LINKS",
  agreedToTerms: "on",
  agreedToPrivacy: "on",
  confirmedAccurate: "on",
};

async function importActions() {
  return import("./actions");
}

beforeEach(() => {
  vi.clearAllMocks();
  isSupabaseConfigured.mockReturnValue(true);
  process.env.NEXT_PUBLIC_SITE_URL = "https://infinitypay.me";
});

// --- signupWithBusinessAction (combined signup) -----------------------

describe("signupWithBusinessAction", () => {
  it("requires a NIDA number, attached to the nidaNumber field", async () => {
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, nidaNumber: "" }));
    expect(state?.errors?.nidaNumber?.[0]).toMatch(/NIDA number is required/i);
    expect(submitMerchantSignup).not.toHaveBeenCalled();
  });

  it("rejects a NIDA number that isn't 20 digits", async () => {
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, nidaNumber: "12345" }));
    expect(state?.errors?.nidaNumber?.[0]).toMatch(/20 digits/i);
    expect(submitMerchantSignup).not.toHaveBeenCalled();
  });

  it("requires a business name", async () => {
    // The Account owner section was removed, so there is no separate first
    // or last name — the business name is what identifies the account.
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, businessName: "" }));
    expect(state?.errors?.businessName?.[0]).toMatch(/business name is required/i);
    expect(submitMerchantSignup).not.toHaveBeenCalled();
  });

  it("requires a valid business email — it is the login email", async () => {
    const { signupWithBusinessAction } = await importActions();
    const missing = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, businessEmail: "" }));
    expect(missing?.errors?.businessEmail?.[0]).toMatch(/email address is required/i);

    const invalid = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, businessEmail: "not-an-email" }));
    expect(invalid?.errors?.businessEmail?.[0]).toMatch(/valid email address/i);
    expect(submitMerchantSignup).not.toHaveBeenCalled();
  });

  it("requires a business phone", async () => {
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, businessPhone: "" }));
    expect(state?.errors?.businessPhone?.[0]).toMatch(/business phone is required/i);
    expect(submitMerchantSignup).not.toHaveBeenCalled();
  });

  it("takes full_name from Your Name and the login email from the business email", async () => {
    submitMerchantSignup.mockResolvedValue({
      merchant_id: "m1",
      merchant_code: "MER-1",
      account_status: "PENDING_VERIFICATION",
      email_confirmation_required: true,
    });
    const { signupWithBusinessAction } = await importActions();

    // With the Account owner section gone, the backend's required
    // full_name/email/contact_phone all come from the business fields.
    // nature_of_business (NOT NULL) reuses the business type, since the
    // Notes field that used to feed it was also removed.
    await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, notes: "Also sells on Instagram" }));
    const payload = submitMerchantSignup.mock.calls[0][0];
    expect(payload).toEqual(
      expect.objectContaining({
        full_name: "Amani Mushi",
        email: "hello@amanitraders.co.tz",
        contact_phone: "+255711222333",
        nature_of_business: "Retail",
      }),
    );
    expect(payload).not.toHaveProperty("notes");
  });

  it("on success (email confirmation required) shows the verify-then-wait message and offers resend", async () => {
    submitMerchantSignup.mockResolvedValue({
      merchant_id: "m1",
      merchant_code: "MER-1",
      account_status: "PENDING_VERIFICATION",
      email_confirmation_required: true,
    });
    const { signupWithBusinessAction } = await importActions();

    const state = await signupWithBusinessAction(null, form(VALID_SIGNUP));

    expect(state?.notice).toMatch(/verify your email, then wait for InfinityPay approval/i);
    expect(state?.awaitingEmailVerification).toBe(true);
    expect(submitMerchantSignup).toHaveBeenCalledWith(
      expect.objectContaining({
        full_name: "Amani Mushi",
        email: "hello@amanitraders.co.tz",
        nida_number: "19900101-12345-12345-12",
        business_name: "Amani Traders",
        business_email: "hello@amanitraders.co.tz",
        business_phone: "+255711222333",
        accepted_terms: true,
      }),
    );
  });

  it("on success (no email confirmation) shows the submitted-for-review message", async () => {
    submitMerchantSignup.mockResolvedValue({
      merchant_id: "m1",
      merchant_code: "MER-1",
      account_status: "PENDING_VERIFICATION",
      email_confirmation_required: false,
    });
    const { signupWithBusinessAction } = await importActions();

    const state = await signupWithBusinessAction(null, form(VALID_SIGNUP));
    expect(state?.notice).toMatch(/submitted for review/i);
    expect(state?.notice).toMatch(/collected offline|additional KYC/i);
    expect(state?.awaitingEmailVerification).toBeFalsy();
  });

  it("maps a backend nida_invalid error onto the NIDA field", async () => {
    submitMerchantSignup.mockRejectedValue(new OnboardingApiError("Enter a valid NIDA number.", "nida_invalid"));
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form(VALID_SIGNUP));
    expect(state?.errors?.nidaNumber?.[0]).toMatch(/valid NIDA/i);
  });

  it("passes the Turnstile token from the form to the API", async () => {
    submitMerchantSignup.mockResolvedValue({
      merchant_id: "m1",
      merchant_code: "MER-1",
      account_status: "PENDING_VERIFICATION",
      email_confirmation_required: true,
    });
    const { signupWithBusinessAction } = await importActions();

    await signupWithBusinessAction(null, form({ ...VALID_SIGNUP, "cf-turnstile-response": "token-123" }));

    expect(submitMerchantSignup.mock.calls[0][0]).toEqual(expect.objectContaining({ turnstile_token: "token-123" }));
  });

  it("asks the person to redo the security check when the API refuses it, keeping their answers", async () => {
    submitMerchantSignup.mockRejectedValue(
      new OnboardingApiError("Please complete the security check and try again.", "captcha_failed"),
    );
    const { signupWithBusinessAction } = await importActions();

    const state = await signupWithBusinessAction(null, form(VALID_SIGNUP));

    expect(state?.formError).toMatch(/security check/i);
    expect(state?.values?.businessName).toBe("Amani Traders");
  });

  it("maps a duplicate-email conflict onto the email field", async () => {
    submitMerchantSignup.mockRejectedValue(new OnboardingApiError("An account with this email already exists.", "conflict"));
    const { signupWithBusinessAction } = await importActions();
    const state = await signupWithBusinessAction(null, form(VALID_SIGNUP));
    expect(state?.errors?.email?.[0]).toMatch(/already exists/i);
  });

  it("never redirects — the merchant must wait for approval", async () => {
    submitMerchantSignup.mockResolvedValue({
      merchant_id: "m1",
      merchant_code: "MER-1",
      account_status: "PENDING_VERIFICATION",
      email_confirmation_required: true,
    });
    const { signupWithBusinessAction } = await importActions();
    // resolves (returns a FormState) rather than throwing a redirect
    await expect(signupWithBusinessAction(null, form(VALID_SIGNUP))).resolves.toBeTruthy();
  });
});

// --- loginAction ------------------------------------------------------

describe("loginAction", () => {
  it("shows a verify-email message (not 'Incorrect email or password') for an unconfirmed account", async () => {
    signInWithPassword.mockResolvedValue({
      data: { user: null, session: null },
      error: { status: 400, code: "email_not_confirmed", message: "Email not confirmed", name: "AuthApiError" },
    });
    const { loginAction } = await importActions();

    const state = await loginAction(null, form({ email: "amani@shop.co.tz", password: "Str0ng!pass" }));

    expect(state?.formError).toMatch(/verify your email before logging in/i);
    expect(state?.formError).not.toMatch(/incorrect email or password/i);
    expect(state?.awaitingEmailVerification).toBe(true);
  });

  it("still shows the generic message for genuinely wrong credentials", async () => {
    signInWithPassword.mockResolvedValue({
      data: { user: null, session: null },
      error: { status: 400, code: "invalid_credentials", message: "Invalid login credentials", name: "AuthApiError" },
    });
    const { loginAction } = await importActions();

    const state = await loginAction(null, form({ email: "amani@shop.co.tz", password: "wrong" }));
    expect(state?.formError).toBe("Incorrect email or password.");
  });

  it.each(["suspended", "closed"])("refuses a %s business and signs it back out", async (merchantStatus) => {
    signInWithPassword.mockResolvedValue({
      data: { user: { id: "u1" }, session: { access_token: "tok" } },
      error: null,
    });
    maybeSingle.mockResolvedValue({ data: null });
    // next_path is still the dashboard: the submission was approved long
    // ago, which is exactly why merchant_status has to be consulted
    // separately rather than inferred from onboarding progress.
    getOnboardingStatus.mockResolvedValue({
      next_path: "/dashboard/overview",
      merchant_status: merchantStatus,
    });
    const { loginAction } = await importActions();

    const state = await loginAction(null, form({ email: "amani@shop.co.tz", password: "Str0ng!pass" }));

    expect(state?.formError).toMatch(/suspended/i);
    // The session cookie this request just set must not survive.
    expect(signOut).toHaveBeenCalled();
  });

  it("lets a pending business in - it needs the portal to finish review", async () => {
    signInWithPassword.mockResolvedValue({
      data: { user: { id: "u1" }, session: { access_token: "tok" } },
      error: null,
    });
    maybeSingle.mockResolvedValue({ data: null });
    getOnboardingStatus.mockResolvedValue({ next_path: "/onboarding", merchant_status: "pending" });
    const { loginAction } = await importActions();

    await expect(
      loginAction(null, form({ email: "amani@shop.co.tz", password: "Str0ng!pass" })),
    ).rejects.toMatchObject({ location: "/onboarding" });
    expect(signOut).not.toHaveBeenCalled();
  });

  it("redirects a verified merchant to their onboarding next_path", async () => {
    signInWithPassword.mockResolvedValue({
      data: { user: { id: "u1" }, session: { access_token: "tok" } },
      error: null,
    });
    maybeSingle.mockResolvedValue({ data: null });
    getOnboardingStatus.mockResolvedValue({ next_path: "/dashboard/overview" });
    const { loginAction } = await importActions();

    await expect(
      loginAction(null, form({ email: "amani@shop.co.tz", password: "Str0ng!pass" })),
    ).rejects.toMatchObject({ location: "/dashboard/overview" });
  });
});

// --- resendVerificationAction ----------------------------------------

describe("resendVerificationAction", () => {
  it("calls Supabase resend and returns a generic confirmation", async () => {
    resend.mockResolvedValue({ error: null });
    const { resendVerificationAction } = await importActions();

    const state = await resendVerificationAction(null, form({ email: "amani@shop.co.tz" }));

    expect(resend).toHaveBeenCalledWith(
      expect.objectContaining({ type: "signup", email: "amani@shop.co.tz" }),
    );
    expect(state?.awaitingEmailVerification).toBe(true);
    expect(state?.notice).toMatch(/fresh link/i);
  });

  it("rejects an obviously invalid email without calling Supabase", async () => {
    const { resendVerificationAction } = await importActions();
    const state = await resendVerificationAction(null, form({ email: "not-an-email" }));
    expect(resend).not.toHaveBeenCalled();
    expect(state?.formError).toMatch(/email address you signed up with/i);
  });
});

// --- where a super admin lands after signing in --------------------------
//
// Logging in used to redirect to /admin and let its layout work out that
// a second factor was needed, then redirect again. A fresh session is
// never aal2, so that bounce always happened: a whole extra page load,
// each step its own round trip to Supabase, between pressing Log In and
// seeing the code box.

describe("loginAction — super admin landing", () => {
  function signedInAsAdmin() {
    isSupabaseConfigured.mockReturnValue(true);
    signInWithPassword.mockResolvedValue({
      data: { user: { id: "admin-1" }, session: { access_token: "at" } },
      error: null,
    });
    maybeSingle.mockResolvedValue({ data: { id: "pa-1" } });
  }

  async function landsAt(fields: Record<string, string>): Promise<string> {
    const { loginAction } = await import("./actions");
    try {
      await loginAction({ errors: {} }, form(fields));
    } catch (error) {
      if (error instanceof RedirectError) return error.location;
      throw error;
    }
    throw new Error("expected a redirect");
  }

  const credentials = { email: "ceo@infinitypay.me", password: "Sup3rSecret!" };

  it("goes straight to the verify page when a factor is enrolled", async () => {
    signedInAsAdmin();
    superAdminMfaRequired.mockReturnValue(true);
    getSuperAdminMfaState.mockResolvedValue("needs-verification");

    expect(await landsAt(credentials)).toBe("/admin-mfa/verify");
  });

  it("goes straight to enrolment when no factor exists yet", async () => {
    signedInAsAdmin();
    superAdminMfaRequired.mockReturnValue(true);
    getSuperAdminMfaState.mockResolvedValue("needs-enrollment");

    expect(await landsAt(credentials)).toBe("/admin-mfa/enroll");
  });

  it("goes to the dashboard when the session already satisfies MFA", async () => {
    signedInAsAdmin();
    superAdminMfaRequired.mockReturnValue(true);
    getSuperAdminMfaState.mockResolvedValue("satisfied");

    expect(await landsAt(credentials)).toBe("/admin");
  });

  it("does not ask about MFA at all while enforcement is off", async () => {
    signedInAsAdmin();
    superAdminMfaRequired.mockReturnValue(false);

    expect(await landsAt(credentials)).toBe("/admin");
    expect(getSuperAdminMfaState).not.toHaveBeenCalled();
  });

  it("sends a non-admin nowhere near /admin", async () => {
    isSupabaseConfigured.mockReturnValue(true);
    signInWithPassword.mockResolvedValue({
      data: { user: { id: "merchant-1" }, session: { access_token: "at" } },
      error: null,
    });
    maybeSingle.mockResolvedValue({ data: null });
    getOnboardingStatus.mockResolvedValue({ next_path: "/dashboard/overview" });

    expect(await landsAt(credentials)).toBe("/dashboard/overview");
  });
});
