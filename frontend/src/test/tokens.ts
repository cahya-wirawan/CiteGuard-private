/* The design tokens of src/index.css, read from the file (Vitest does not load
   CSS), and the WCAG 2.2 contrast ratio. */

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

/** Vitest runs with the frontend directory as its working directory. */
export const indexCss = readFileSync(resolve(process.cwd(), "src/index.css"), "utf8");

function block(selector: RegExp): Record<string, string> {
  const match = indexCss.match(selector);
  if (!match?.[1]) throw new Error(`No ${selector} block in index.css`);
  const tokens: Record<string, string> = {};
  for (const [, name, value] of match[1].matchAll(/--([\w-]+):\s*(#[0-9a-fA-F]{6})\s*;/g)) {
    tokens[name!] = value!.toLowerCase();
  }
  return tokens;
}

export const LIGHT = block(/\n:root \{([\s\S]*?)\n\}/);
export const DARK = { ...LIGHT, ...block(/\n:root\.dark \{([\s\S]*?)\n\}/) };

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const channel = parseInt(hex.slice(i, i + 2), 16) / 255;
    return channel <= 0.03928 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r! + 0.7152 * g! + 0.0722 * b!;
}

export function contrast(a: string, b: string): number {
  const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (high! + 0.05) / (low! + 0.05);
}
