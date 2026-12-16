// Snip's main flows, end to end in a real browser against the docker compose stack (PRD v1.1 "Quality").
// Each run makes a new company on a made-up domain, so it can run again and again on the same stack.
//
//   1. Sign up: company, owner, emailed 6-digit code                         (FR-C1, AC1)
//   2. The admin invites a coordinator; a resent invite kills the old link    (FR-I1–I6, AC3)
//   3. The coordinator sets a password from the email and is signed in        (FR-I5)
//   4. They make a workspace and a short link; the link redirects (302)       (FR-L1, AC9)
//   5. Sign out, sign back in with the password                               (FR-A1)
import { expect, test, type Page } from "@playwright/test";
import { API } from "../playwright.config";
import * as mail from "./mailpit";

test.describe.configure({ mode: "serial" }); // each step uses the people the step before made

const run = Date.now().toString(36);
const domain = `e2e${run}.in`;
const company = `E2E ${run}`;
const admin = { name: "Asha Admin", email: `asha@${domain}` };
const coordinator = { name: "Kabir Coordinator", email: `kabir@${domain}` };
// Made up here for this run only; never a real person's password. Random, and nothing like the name, email or
// company (Snip refuses a password that contains them).
const password = `Lantern-${Math.random().toString(36).slice(2, 10)}-river!`;
const alias = `e2e-${run}`;

async function signOut(page: Page) {
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page).toHaveURL(/\/login/);
}

test("1 · sign up a company with an emailed code", async ({ page }) => {
  await page.goto("/signup");
  await page.getByLabel("Company name").fill(company);
  await page.getByLabel("Your full name").fill(admin.name);
  await page.getByLabel("Work email").fill(admin.email);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Confirm password").fill(password);
  await page.getByRole("button", { name: "Email me a code" }).click();

  await expect(page.getByRole("heading", { name: "Confirm your email" })).toBeVisible();
  await page.getByLabel("6-digit code").fill(await mail.code(admin.email));
  await page.getByRole("button", { name: `Create ${company}` }).click();

  // The next thing a new admin does: invite the team.
  await expect(page).toHaveURL(/\/admin\/users\/new/);
});

test("2–3 · invite a coordinator, resend kills the old link, the new one activates", async ({ page }) => {
  // Admins sign in with a password, then an emailed code.
  await page.goto("/admin/login");
  await page.getByLabel("Admin email").fill(admin.email);
  await page.getByRole("textbox", { name: "Password" }).fill(password);
  const before = await mail.count(admin.email);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await page.locator("#otp").fill(await mail.code(admin.email, before));
  await page.getByRole("button", { name: "Verify" }).click();
  await expect(page).not.toHaveURL(/\/login/);

  await page.goto("/admin/users/new");
  await page.getByLabel("Full name").fill(coordinator.name);
  await page.getByLabel("Work email").fill(coordinator.email);
  await page.getByRole("radio", { name: /Coordinator/ }).click();
  await page.getByRole("button", { name: "Send invite" }).click();
  const firstLink = await mail.link(coordinator.email, "/auth/activate");

  // AC3: resend, and the first link stops working (INVITE_RESEND_SECONDS is 1 for this run).
  await page.goto("/admin/users");
  await page.waitForTimeout(1_500); // past the resend cooldown (1 s in this run, 60 s normally)
  await page.getByRole("row", { name: new RegExp(coordinator.name) }).getByRole("button", { name: "Resend" }).click();
  const secondLink = await mail.link(coordinator.email, "/auth/activate", 1);
  expect(secondLink).not.toBe(firstLink);
  await signOut(page);

  await page.goto(firstLink);
  await expect(page.getByTestId("link-problem")).toBeVisible();

  // The new link: choose a password, and the invite signs them straight in (FR-I5).
  await page.goto(secondLink);
  await page.getByLabel("Password", { exact: true }).fill(password);
  await page.getByLabel("Type it again").fill(password);
  await page.getByRole("button", { name: "Save password and activate" }).click();
  await expect(page).toHaveURL(/\/home/);
  await expect(page.getByText("You're signed in by opening your invite link.")).toBeVisible();

  // Used once: opening it again says so.
  await page.goto(secondLink);
  await expect(page.getByTestId("link-problem")).toBeVisible();
});

test("4–5 · sign in, make a workspace and a short link that redirects", async ({ page, request }) => {
  await page.goto("/login");
  await page.getByLabel("Work email").fill(coordinator.email);
  await page.getByRole("textbox", { name: "Password" }).fill(password);
  await page.getByRole("button", { name: "Continue", exact: true }).click();
  await expect(page).toHaveURL(/\/home/);

  await page.goto("/workspaces/new");
  await page.getByLabel("Name").fill(`Diwali ${run}`);
  await page.getByRole("button", { name: "Create workspace" }).click();
  await expect(page).toHaveURL(/\/workspaces\/\d+/);

  await page.goto("/links");
  await page.getByLabel("Destination URL").fill(`https://example.com/${run}`);
  await page.getByLabel(/Short link/).fill(alias);
  await page.getByRole("button", { name: "Create link" }).click();
  await expect(page.getByText(new RegExp(`Created .*${alias}`))).toBeVisible();

  // The public short link: a visitor gets a 302 to the destination.
  const visit = await request.get(`${API}/${alias}`, { maxRedirects: 0 });
  expect(visit.status()).toBe(302);
  expect(visit.headers()["location"]).toBe(`https://example.com/${run}`);

  // Sign out, and the pages are closed again.
  await signOut(page);
  await page.goto("/links");
  await expect(page).toHaveURL(/\/login/);
});
