/** Drive the actual Travel trip page through the native, loopback-only paired fixture. */
import assert from "node:assert/strict";
import { createHash, X509Certificate } from "node:crypto";
import { readFileSync } from "node:fs";
import { spawn } from "node:child_process";
import { createRequire } from "node:module";
import { once } from "node:events";
import process from "node:process";
import { setTimeout as delay } from "node:timers/promises";

const config = JSON.parse(await new Promise((resolve, reject) => {
  let input = "";
  process.stdin.setEncoding("utf8").on("data", (part) => { input += part; });
  process.stdin.on("end", () => resolve(input));
  process.stdin.on("error", reject);
}));
const { chromium } = createRequire(import.meta.url)(process.argv[2]);
const origin = new URL(config.origin);
const certificate = new X509Certificate(readFileSync(config.ca));
const pinnedKey = createHash("sha256").update(certificate.publicKey.export({
  format: "der", type: "spki",
})).digest("base64");
const server = spawn(process.execPath, [
  "node_modules/next/dist/bin/next", "dev", "--webpack", "--hostname", origin.hostname, "--port", origin.port,
  "--experimental-https", "--experimental-https-cert", config.ca,
  "--experimental-https-key", config.tlsKey, "--experimental-https-ca", config.ca,
], {
  cwd: config.frontend,
  env: {
    PATH: process.env.PATH,
    NEXT_TELEMETRY_DISABLED: "1",
    NODE_EXTRA_CA_CERTS: config.ca,
    TRAVEL_API_URL: config.api,
    TRAVEL_WEB_PUBLIC_ORIGIN: config.origin,
    TRAVEL_DEPLOYMENT_MODE: "local",
    NEXT_PUBLIC_TRAVEL_PRIVATE_PLAN_DEMO: "1",
  },
  stdio: ["ignore", process.stderr, "inherit"],
});
let browser;
try {
  const nativeStatus = await fetch(`${config.api}/v1/auth/session`, {
    headers: { Cookie: `__Host-travel_session=${config.session}` },
  });
  assert.equal(nativeStatus.status, 200);
  assert.equal((await nativeStatus.json()).authenticated, true);
  const deadline = Date.now() + 45_000;
  for (;;) {
    assert(server.exitCode === null && Date.now() < deadline, "Travel server did not start");
    if (await fetch(config.origin, { redirect: "manual" }).catch(() => null)) break;
    await delay(400);
  }
  browser = await chromium.launch({
    executablePath: process.env.TRAVEL_PAIR_CHROMIUM ?? "/usr/bin/chromium",
    headless: true,
    args: [
      "--no-sandbox", "--disable-background-networking", "--disable-component-update",
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      `--ignore-certificate-errors-spki-list=${pinnedKey}`,
    ],
  });
  const context = await browser.newContext({ viewport: { width: 420, height: 860 } });
  await context.addCookies([
    { name: "__Host-travel_session", value: config.session, url: config.origin, secure: true, httpOnly: true },
    { name: "__Host-travel_csrf", value: config.csrf, url: config.origin, secure: true },
  ]);
  let confirmPosts = 0;
  let previewPosts = 0;
  let failedExternal = 0;
  let intentionallyLost = false;
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== config.origin) {
      failedExternal += 1;
      await route.abort();
    } else if (url.pathname.endsWith("/private-plan/confirm")) {
      assert.equal(route.request().method(), "POST");
      assert.deepEqual(Object.keys(route.request().postDataJSON()), ["intent"]);
      confirmPosts += 1;
      const response = await route.fetch();
      assert.equal(response.status(), 200);
      intentionallyLost = true;
      await route.abort("failed");
    } else {
      if (url.pathname.endsWith("/private-plan/preview")) previewPosts += 1;
      await route.continue();
    }
  });
  const page = await context.newPage();
  const open = () => page.getByRole("button", { name: "Ask Personal AI about this trip" }).click();
  const counts = async () => {
    const response = await fetch(config.counts, { headers: { "X-Allocator": config.allocator } });
    assert.equal(response.status, 200);
    return [ ...(await response.json()) ];
  };
  const pageResponse = await page.goto(`${config.origin}/trips/${config.trip}`);
  console.error("Trip navigation", pageResponse?.status(), new URL(page.url()).pathname.startsWith("/trips/"));
  page.on("response", (response) => {
    if (new URL(response.url()).pathname.startsWith("/api/")) {
      console.error("Travel browser API", response.request().method(), response.status());
    }
  });
  await open();
  const panel = page.getByRole("region", { name: "Private planning demo" });
  await panel.getByLabel("Planning question").fill(config.prompt);
  await panel.getByRole("button", { name: "Preview private context" }).click();
  await panel.getByRole("heading", { name: "Context for this trip" }).waitFor();
  assert.equal(await panel.getByText(config.prompt, { exact: true }).count(), 1);
  assert.equal(await panel.getByText("Trip title and revision", { exact: true }).count(), 1);
  assert.equal(await panel.getByText(/Excludes bookings, addresses, attachments/).count(), 1);
  assert.deepEqual(await counts(), [0, 0]);
  const confirm = panel.getByRole("button", { name: "Confirm synthetic send" });
  await confirm.evaluate((button) => { button.click(); button.click(); });
  await panel.getByRole("button", { name: "Check original status" }).waitFor();
  assert(intentionallyLost);
  assert.deepEqual(await counts(), [1, 1]);
  await page.reload();
  await open();
  await panel.getByRole("heading", { name: "Verified synthetic answer" }).waitFor();
  assert.equal(await panel.getByRole("button", { name: "Confirm synthetic send" }).count(), 0);
  assert.deepEqual(await counts(), [1, 1]);
  await page.goto(`${config.origin}/trips/${config.other}`);
  await open();
  await panel.getByText("Private planning is unavailable for this trip.").waitFor();
  assert.equal(await panel.getByLabel("Planning question").count(), 0);
  await page.getByRole("button", { name: "Close assistant" }).click();
  assert.equal(await page.getByRole("dialog").count(), 0);
  await page.getByRole("button", { name: "Edit trip", exact: true }).click();
  await page.getByLabel("Trip title").fill("Demo Inland manual edit");
  await page.getByRole("button", { name: "Save trip", exact: true }).click();
  await page.getByRole("heading", { name: "Demo Inland manual edit", exact: true }).waitFor();
  await page.evaluate(() => fetch("https://egress-sentinel.invalid").catch(() => null));
  assert.equal(failedExternal, 1);
  assert.deepEqual(await counts(), [1, 1]);
  assert.equal(previewPosts, 1);
  assert.equal(confirmPosts, 1);
  process.stdout.write(JSON.stringify({
    previewPosts, confirmPosts, reloadRecovered: true, unavailableOtherTrip: true,
    manualEditSaved: true,
    previewReceiverPosts: 0, terminalReceiverPosts: 1, browserExternalDenials: failedExternal,
  }));
} finally {
  try {
    await browser?.close();
  } finally {
    if (server.exitCode === null) {
      server.kill("SIGTERM");
      await once(server, "exit");
    }
  }
}
