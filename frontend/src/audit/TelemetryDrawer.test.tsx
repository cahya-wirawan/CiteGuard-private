/* W3-11: the telemetry drawer with the keyboard. */

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";

import type { VerdictReady } from "@/audit/events";
import type { RunProgress } from "@/audit/telemetry";
import { TelemetryDrawer } from "@/audit/TelemetryDrawer";
import { seriousViolations } from "@/test/axe";

const verdict = { status: "SUPPORTED", ungrounded: false, suppressed: false } as VerdictReady;

const progress: RunProgress = {
  claims: [
    { claimId: "a", citeKey: "okafor2019", lineStart: 6, lineEnd: 6, steps: [], cacheHit: false, verdict, patchReady: false },
    { claimId: "b", citeKey: "marsh2022", lineStart: 14, lineEnd: 14, steps: [], cacheHit: false, verdict: null, patchReady: false },
  ],
  done: 1,
  cacheHits: 0,
  tokens: 0,
  patches: 0,
  end: null,
  lastSeq: 3,
};

test("a claim still being audited is focusable and says why it cannot be opened", async () => {
  const user = userEvent.setup();
  const onSelect = vi.fn();
  render(
    <TelemetryDrawer progress={progress} state="live" traceUrl={null} selectedClaimId={null} onSelect={onSelect} defaultOpen />,
  );
  const pending = screen.getByRole("button", { name: /L14 · marsh2022/ });
  expect(pending).toHaveAttribute("aria-disabled", "true");
  expect(pending).toHaveAccessibleDescription("This claim opens in the panes once its verdict arrives.");
  pending.focus();
  await user.keyboard("{Enter}");
  expect(onSelect).not.toHaveBeenCalled();

  await user.click(screen.getByRole("button", { name: /L6 · okafor2019/ }));
  expect(onSelect).toHaveBeenCalledWith("a");
  expect(await seriousViolations()).toEqual([]);
});

test("Escape closes the open drawer, returns focus to its toggle and goes no further", async () => {
  const user = userEvent.setup();
  const outside = vi.fn();
  window.addEventListener("keydown", outside);
  render(
    <TelemetryDrawer progress={progress} state="live" traceUrl={null} selectedClaimId={null} onSelect={() => {}} defaultOpen />,
  );
  screen.getByRole("button", { name: /L6 · okafor2019/ }).focus();
  await user.keyboard("{Escape}");
  const toggle = screen.getByRole("button", { name: "Telemetry" });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(document.activeElement).toBe(toggle);
  expect(outside).not.toHaveBeenCalled();
  window.removeEventListener("keydown", outside);
});

test("a lost stream offers to reconnect", async () => {
  const user = userEvent.setup();
  const onRetry = vi.fn();
  render(
    <TelemetryDrawer progress={progress} state="lost" traceUrl={null} selectedClaimId={null} onSelect={() => {}} onRetry={onRetry} />,
  );
  expect(screen.getByRole("status")).toHaveTextContent("Connection lost");
  await user.click(screen.getByRole("button", { name: "Reconnect" }));
  expect(onRetry).toHaveBeenCalledOnce();
});

test("the accessibility check finds a real violation", async () => {
  render(<img src="figure.png" />);
  expect((await seriousViolations()).map((v) => v.id)).toContain("image-alt");
});
