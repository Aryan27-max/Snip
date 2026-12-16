// Reads the emails Snip sent, from Mailpit's API (the compose stack catches all mail there), the way a person
// would open their inbox: the newest message to an address, its 6-digit code, or its link.
import { expect } from "@playwright/test";
import { MAIL } from "../playwright.config";

type Summary = { ID: string; Created: string; To: { Address: string }[]; Subject: string };

async function messagesTo(address: string): Promise<Summary[]> {
  const response = await fetch(`${MAIL}/api/v1/search?query=${encodeURIComponent(`to:"${address}"`)}&limit=50`);
  if (!response.ok) throw new Error(`Mailpit answered ${response.status}: is the compose stack up?`);
  const data = (await response.json()) as { messages: Summary[] };
  return data.messages ?? [];
}

/** The text of the newest email to `address`, waiting up to 10 s for it. With `after`, only one newer than that many emails. */
export async function newestText(address: string, after = 0): Promise<string> {
  let found: Summary | undefined;
  await expect
    .poll(async () => {
      const all = await messagesTo(address);
      found = all.length > after ? all[0] : undefined; // newest first
      return Boolean(found);
    }, { message: `an email to ${address}`, timeout: 10_000 })
    .toBe(true);
  const message = (await (await fetch(`${MAIL}/api/v1/message/${found!.ID}`)).json()) as { Text: string; HTML: string };
  return `${message.Text}\n${message.HTML}`;
}

export async function count(address: string): Promise<number> {
  return (await messagesTo(address)).length;
}

export async function code(address: string, after = 0): Promise<string> {
  const text = await newestText(address, after);
  const match = text.match(/\b(\d{6})\b/);
  if (!match) throw new Error(`no 6-digit code in the email to ${address}`);
  return match[1];
}

export async function link(address: string, path: string, after = 0): Promise<string> {
  const text = await newestText(address, after);
  const match = text.match(new RegExp(`https?://[^\\s"'<>]+${path.replace(/\//g, "\\/")}\\?[^\\s"'<>]+`));
  if (!match) throw new Error(`no ${path} link in the email to ${address}`);
  return match[0].replace(/&amp;/g, "&");
}
