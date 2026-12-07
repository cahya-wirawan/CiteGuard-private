import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";

import { Walkthrough } from "@/onboarding/Walkthrough";

const currentStep = () =>
  within(screen.getByRole("list", { name: "Steps" }))
    .getAllByRole("button")
    .find((button) => button.getAttribute("aria-current") === "step");

test("the walkthrough moves through its four steps with Next, Back and the step list", async () => {
  const user = userEvent.setup();
  render(<Walkthrough />);

  expect(screen.getByRole("heading", { name: "1. Add a chapter" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Back" })).toBeDisabled();
  expect(currentStep()).toHaveTextContent("Add a chapter");

  await user.click(screen.getByRole("button", { name: "Next" }));
  expect(screen.getByRole("heading", { name: "2. Add the papers it cites" })).toBeInTheDocument();
  expect(currentStep()).toHaveTextContent("Add the papers it cites");

  await user.click(screen.getByRole("button", { name: "4. Review the result" }));
  expect(screen.getByRole("heading", { name: "4. Review the result" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Next" })).toBeDisabled();

  await user.click(screen.getByRole("button", { name: "Back" }));
  expect(screen.getByRole("heading", { name: "3. Audit the chapter" })).toBeInTheDocument();
});
