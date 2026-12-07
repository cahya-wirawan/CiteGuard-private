import "@testing-library/jest-dom/vitest";

import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// jsdom does no layout. CodeMirror measures text ranges, which jsdom lacks.
const noRects = () => ({ length: 0, item: () => null, [Symbol.iterator]: [][Symbol.iterator] });
Range.prototype.getClientRects ??= noRects as unknown as () => DOMRectList;
Range.prototype.getBoundingClientRect ??= () => new DOMRect();

afterEach(() => {
  cleanup();
  // Each test starts without remembered choices (theme, hidden steps, welcome seen).
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
