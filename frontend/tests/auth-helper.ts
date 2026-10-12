import { readFileSync } from "node:fs";
import { expect, type Page } from "@playwright/test";

export const fixtures = JSON.parse(
  readFileSync(
    process.env.E2E_CREDENTIALS_FILE ?? "../.secrets/browser_fixture.json",
    "utf8",
  ),
) as {
  prefix: string;
  cloud: { hidden_asset_id: string };
  accounts: Record<string, { username: string; password: string }>;
};
export async function authenticate(page: Page, key: string) {
  const account = fixtures.accounts[key];
  const session = await page.request.get("/api/v1/auth/session");
  const origin = new URL(session.url()).origin;
  const login = await page.request.post("/api/v1/auth/login", {
    headers: {
      "X-CSRFToken": (await session.json()).csrf_token,
      Origin: origin,
    },
    data: { username: account.username, password: account.password },
  });
  expect(login.status()).toBe(200);
  expect((await login.json()).user.username).toBe(account.username);
}
