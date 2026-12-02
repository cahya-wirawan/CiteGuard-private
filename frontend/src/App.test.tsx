import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import { App } from "./App";

test("shows the project name and the version from the VERSION file", () => {
  // Vitest runs with the frontend directory as its working directory.
  const version = readFileSync(resolve(process.cwd(), "../VERSION"), "utf8").trim();

  render(<App />);

  expect(screen.getByRole("heading", { name: "CiteGuard" })).toBeDefined();
  expect(screen.getByText(`Version ${version}`)).toBeDefined();
});
