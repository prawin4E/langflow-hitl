/**
 * E2E tests for the HumanInput component (Phase 1, user-at-canvas).
 *
 * What's covered:
 *   1. Text-kind prompt: prompt appears, user types a response, flow completes.
 *   2. Approve/deny prompt: Approve button submits "approved", flow completes.
 *
 * Prerequisites (MUST be in place before un-`fixme`-ing these tests):
 *   - `tests/assets/human_input_flow.json` — a saved flow built in the canvas
 *     containing ChatInput → HumanInput → ChatOutput, with `response_kind`
 *     wired to a tweak so we can flip it per test (or two separate flows;
 *     see `humanInputAssetPath` below).
 *   - The dev backend running with `--workers 1` (Phase 1 in-memory storage
 *     is process-local).
 *   - Frontend dev server running.
 *
 * Why `test.fixme`?
 *   These tests reference `human_input_flow.json` which is not in the repo
 *   yet. Building that flow by hand in JSON is a 1000+ line exercise —
 *   the practical workflow is: spin up the app, drag the three components
 *   onto the canvas, connect them, save, then export the flow JSON to
 *   `tests/assets/`. Once that file exists, change `test.fixme` to `test`.
 */

import { readFileSync } from "fs";
import { expect, test } from "../../fixtures";
import { awaitBootstrapTest } from "../../utils/await-bootstrap-test";
import { simulateDragAndDrop } from "../../utils/simulate-drag-and-drop";

// Adjust per-test if you create separate flows for each response_kind.
const humanInputAssetPath = "tests/assets/human_input_flow.json";

/**
 * Drop a HumanInput-flow asset onto an empty canvas, optionally rewriting
 * the `response_kind` tweak. Returns when the canvas is settled.
 */
async function loadHumanInputFlow(
  page: import("@playwright/test").Page,
  responseKind: "text" | "approve_deny",
) {
  const raw = readFileSync(humanInputAssetPath, "utf-8");
  const parsed = JSON.parse(raw);
  // Patch the response_kind on the HumanInput vertex's template.value if
  // present so a single asset can drive both tests.
  for (const node of parsed.data?.nodes ?? []) {
    const tmpl = node?.data?.node?.template;
    if (tmpl?._type !== undefined && node?.data?.type === "HumanInput") {
      if (tmpl.response_kind) tmpl.response_kind.value = responseKind;
    }
  }

  await awaitBootstrapTest(page);
  await simulateDragAndDrop(
    page,
    humanInputAssetPath,
    "cards-wrapper",
    JSON.stringify(parsed),
  );

  await page.waitForSelector('[data-testid="canvas_controls_dropdown"]', {
    timeout: 60000,
  });
}

test.fixme(
  "human input prompt (text) — user types a response and flow completes",
  { tag: ["@release", "@workspace", "@components"] },
  async ({ page }) => {
    await loadHumanInputFlow(page, "text");

    // Open the Playground and send the initial chat message.
    await page.getByRole("button", { name: "Playground", exact: true }).click();
    await page.waitForSelector('[data-testid="input-chat-playground"]', {
      timeout: 60000,
    });
    await page.getByTestId("input-chat-playground").fill("Start the flow");
    await page.getByTestId("button-send").click();

    // The HumanInput vertex pauses; F4 sets WAITING_FOR_USER.
    // Vertex badge: data-testid pattern in NodeStatus is
    //   node_status_icon_{display_name}_{buildStatus.toLowerCase()}
    await expect(
      page.getByTestId("node_status_icon_human input_waiting_for_user"),
    ).toBeVisible({ timeout: 30000 });

    // Inline prompt card from F5.
    const promptCard = page.getByTestId("human-input-prompt").first();
    await expect(promptCard).toBeVisible();

    // Type a response and submit.
    await page
      .getByTestId("human-input-prompt-text-input")
      .fill("approved by playwright");
    await page.getByTestId("human-input-prompt-send").click();

    // Prompt card should disappear once `human_input_received` clears it.
    await expect(promptCard).not.toBeVisible({ timeout: 15000 });

    // Vertex flips to BUILT after `end_vertex` fires.
    await expect(
      page.getByTestId("node_status_icon_human input_built"),
    ).toBeVisible({ timeout: 15000 });

    // ChatOutput should ultimately render the value the user submitted
    // (assuming the demo flow forwards it). Use a flexible selector since
    // chat-message text may live inside multiple wrappers.
    await expect(
      page.locator('[data-testid^="chat-message-AI"]').last(),
    ).toContainText("approved by playwright", { timeout: 30000 });
  },
);

test.fixme(
  "human input prompt (approve_deny) — Approve button submits 'approved'",
  { tag: ["@release", "@workspace", "@components"] },
  async ({ page }) => {
    await loadHumanInputFlow(page, "approve_deny");

    await page.getByRole("button", { name: "Playground", exact: true }).click();
    await page.waitForSelector('[data-testid="input-chat-playground"]', {
      timeout: 60000,
    });
    await page.getByTestId("input-chat-playground").fill("Start the flow");
    await page.getByTestId("button-send").click();

    await expect(
      page.getByTestId("node_status_icon_human input_waiting_for_user"),
    ).toBeVisible({ timeout: 30000 });

    const promptCard = page.getByTestId("human-input-prompt").first();
    await expect(promptCard).toBeVisible();

    // approve_deny variant exposes Approve / Deny buttons (no text input).
    await expect(
      page.getByTestId("human-input-prompt-text-input"),
    ).toBeHidden();
    await page.getByTestId("human-input-prompt-approve").click();

    await expect(promptCard).not.toBeVisible({ timeout: 15000 });
    await expect(
      page.getByTestId("node_status_icon_human input_built"),
    ).toBeVisible({ timeout: 15000 });

    await expect(
      page.locator('[data-testid^="chat-message-AI"]').last(),
    ).toContainText("approved", { timeout: 30000 });
  },
);

/**
 * Lightweight DOM-only assertions that DON'T need a real backend or a flow
 * asset — they verify the prompt card markup directly by injecting state
 * into flowStore. Useful as a smoke test you can run without Phase-1's
 * `--workers 1` constraint.
 *
 * Skipped by default; flip on with `test()` for ad-hoc local checks.
 */
test.fixme(
  "human input prompt UI renders without a backend (DOM smoke)",
  async ({ page }) => {
    await awaitBootstrapTest(page, { skipModal: true });

    await page.evaluate(() => {
      // @ts-expect-error -- runtime store access for a smoke check
      const store = (window as any).useFlowStore?.getState?.();
      store?.setPendingHumanInput({
        token: "smoke-token",
        flowId: "flow",
        runId: "run",
        vertexId: "HumanInput-Smoke",
        prompt: "Smoke test prompt",
        responseKind: "text",
        expiresAt: new Date(Date.now() + 60_000).toISOString(),
      });
    });

    await expect(
      page.getByTestId("human-input-prompt").first(),
    ).toBeVisible();
    await expect(
      page.getByTestId("human-input-prompt-text-input"),
    ).toBeVisible();
    await expect(page.getByTestId("human-input-prompt-send")).toBeDisabled();
  },
);
