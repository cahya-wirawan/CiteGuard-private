import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { expect, test } from "vitest";

import { App, createQueryClient } from "./App";
import { markWelcomeSeen } from "./onboarding/welcome";
import { DEMO, installFakeApi, PASSWORD } from "./test/fakeApi";

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{location.pathname + location.search}</output>;
}

function renderApp(path: string) {
  const user = userEvent.setup();
  render(
    <MemoryRouter initialEntries={[path]}>
      <App queryClient={createQueryClient()} />
      <LocationProbe />
    </MemoryRouter>,
  );
  return user;
}

const location = () => screen.getByTestId("location").textContent;

const PROJECT = {
  id: "0190a3c4-0000-7000-8000-000000000042",
  title: "Robust Retrieval for Low-Resource QA",
  created_at: "2026-11-02T09:30:00Z",
};

test("shows the version from the VERSION file", async () => {
  // Vitest runs with the frontend directory as its working directory.
  const version = readFileSync(resolve(process.cwd(), "../VERSION"), "utf8").trim();
  installFakeApi();

  renderApp("/login");

  expect(await screen.findByText(`Version ${version}`)).toBeInTheDocument();
});

test("a logged-out visitor is sent to the login page", async () => {
  installFakeApi({ session: "none" });

  renderApp("/projects");

  expect(await screen.findByRole("heading", { name: "Log in" })).toBeInTheDocument();
  expect(location()).toBe("/login");
});

test("a visitor at the site's root reads what CiteGuard does and can log in", async () => {
  installFakeApi({ session: "none" });
  const user = renderApp("/");

  expect(
    await screen.findByRole("heading", { level: 1, name: /checked against the paper it cites/ }),
  ).toBeInTheDocument();
  expect(location()).toBe("/");
  await user.click(screen.getAllByRole("link", { name: "Log in" })[0]!);
  expect(await screen.findByRole("heading", { name: "Log in" })).toBeInTheDocument();
});

test("a logged-in user at the site's root goes on to the projects", async () => {
  installFakeApi({ session: "valid", projects: [PROJECT] });

  renderApp("/");

  expect(await screen.findByRole("link", { name: new RegExp(PROJECT.title) })).toBeInTheDocument();
  expect(location()).toBe("/projects");
});

test("a logged-in user finds the page under About, with a way back to the projects", async () => {
  installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderApp("/projects");

  await user.click(await screen.findByRole("link", { name: "About" }));

  expect(location()).toBe("/about");
  expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument();
  expect(
    (await screen.findAllByRole("link", { name: "Open your projects" }))[0],
  ).toHaveAttribute("href", "/projects");
});

test("a first visit without projects shows the welcome page once", async () => {
  installFakeApi({ session: "valid", projects: [] });
  const user = renderApp("/projects");

  expect(await screen.findByRole("heading", { name: "Welcome to CiteGuard" })).toBeInTheDocument();
  expect(location()).toBe("/welcome");
  expect(screen.getByRole("heading", { name: "1. Add a chapter" })).toBeInTheDocument();

  await user.click(screen.getByRole("link", { name: "Go to your projects" }));
  expect(await screen.findByText("No projects yet")).toBeInTheDocument();
  expect(location()).toBe("/projects");
  expect(screen.getByRole("link", { name: "See how CiteGuard is used" })).toHaveAttribute(
    "href",
    "/welcome",
  );
});

test("the first project created on the welcome page opens", async () => {
  const fake = installFakeApi({ session: "valid", projects: [] });
  const user = renderApp("/welcome");

  await user.type(await screen.findByLabelText("Title"), "Citation Faithfulness in Theses");
  await user.click(screen.getByRole("button", { name: "Create project" }));

  await waitFor(() => expect(location()).toBe(`/projects/${fake.projects[0]!.id}`));
});

test("logging in in dev mode opens the page the visitor asked for", async () => {
  const fake = installFakeApi({ session: "none", projects: [PROJECT] });
  const user = renderApp(`/projects/${PROJECT.id}`);

  await user.type(await screen.findByLabelText("Email"), DEMO.email);
  await user.type(screen.getByLabelText("Password"), PASSWORD);
  await user.click(screen.getByRole("button", { name: "Log in" }));

  expect(await screen.findByRole("heading", { name: PROJECT.title })).toBeInTheDocument();
  expect(location()).toBe(`/projects/${PROJECT.id}`);
  expect(fake.calls).toContain("POST /api/v1/auth/dev/login");
});

test("a wrong password shows an error and stays on the login page", async () => {
  installFakeApi({ session: "none" });
  const user = renderApp("/login");

  await user.type(await screen.findByLabelText("Email"), DEMO.email);
  await user.type(screen.getByLabelText("Password"), "wrong-password");
  await user.click(screen.getByRole("button", { name: "Log in" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("The email or password is wrong.");
  expect(location()).toBe("/login");
});

test("prod mode offers Google login instead of a password form", async () => {
  const fake = installFakeApi({ session: "none" });
  fake.config = { auth_mode: "prod", login_url: "/api/v1/auth/google/login" };

  renderApp("/login?error=email_not_verified");

  const link = await screen.findByRole("link", { name: "Continue with Google" });
  expect(link).toHaveAttribute("href", "/api/v1/auth/google/login");
  expect(screen.queryByLabelText("Password")).not.toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("email address is not verified");
});

test("registering creates an account and opens the welcome page", async () => {
  const fake = installFakeApi({ session: "none" });
  const user = renderApp("/register");

  await user.type(await screen.findByLabelText("Email"), "new@citeguard.local");
  await user.type(screen.getByLabelText("Password"), "short");
  await user.click(screen.getByRole("button", { name: "Create account" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("at least 8 characters");
  expect(fake.calls).not.toContain("POST /api/v1/auth/dev/register");

  await user.type(screen.getByLabelText("Password"), "-but-long-enough");
  await user.click(screen.getByRole("button", { name: "Create account" }));

  // A new account has no project yet, so it starts with the welcome page.
  expect(await screen.findByRole("heading", { name: "Welcome to CiteGuard" })).toBeInTheDocument();
  expect(location()).toBe("/welcome");
});

test("registering an existing email says so", async () => {
  installFakeApi({ session: "none" });
  const user = renderApp("/register");

  await user.type(await screen.findByLabelText("Email"), DEMO.email);
  await user.type(screen.getByLabelText("Password"), PASSWORD);
  await user.click(screen.getByRole("button", { name: "Create account" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("already registered");
});

test("the project list shows the user's projects, oldest first", async () => {
  const second = { ...PROJECT, id: `${PROJECT.id.slice(0, -1)}3`, title: "Second thesis" };
  installFakeApi({ session: "valid", projects: [PROJECT, second] });

  renderApp("/projects");

  const list = await screen.findByRole("list");
  const titles = within(list).getAllByRole("link").map((link) => link.textContent);
  expect(titles[0]).toContain(PROJECT.title);
  expect(titles[1]).toContain("Second thesis");
  expect(screen.getByText(DEMO.display_name!)).toBeInTheDocument();
});

test("creating a project adds it to the list", async () => {
  const fake = installFakeApi({ session: "valid", projects: [] });
  markWelcomeSeen(DEMO.id);
  const user = renderApp("/projects");

  expect(await screen.findByText("No projects yet")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Create project" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Give the project a title.");

  await user.type(screen.getByLabelText("Title"), "  Citation Faithfulness in Theses  ");
  await user.click(screen.getByRole("button", { name: "Create project" }));

  expect(await screen.findByRole("link", { name: /Citation Faithfulness in Theses/ })).toBeInTheDocument();
  expect(screen.getByLabelText("Title")).toHaveValue("");
  expect(fake.projects.map((p) => p.title)).toEqual(["Citation Faithfulness in Theses"]);
});

test("an expired session is refreshed without leaving the page", async () => {
  const fake = installFakeApi({ session: "expired", projects: [PROJECT] });

  renderApp("/projects");

  expect(await screen.findByRole("link", { name: new RegExp(PROJECT.title) })).toBeInTheDocument();
  expect(fake.calls).toContain("POST /api/v1/auth/refresh");
});

test("another user's project answers not found", async () => {
  installFakeApi({ session: "valid", projects: [] });

  renderApp(`/projects/${PROJECT.id}`);

  expect(await screen.findByRole("heading", { name: "Project not found" })).toBeInTheDocument();
});

test("logging out returns to the login page", async () => {
  const fake = installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderApp("/projects");

  await user.click(await screen.findByRole("button", { name: "Log out" }));

  await waitFor(() => expect(location()).toBe("/login"));
  expect(fake.calls).toContain("POST /api/v1/auth/logout");
  expect(await screen.findByRole("heading", { name: "Log in" })).toBeInTheDocument();
});

test("unknown paths show a not-found page", async () => {
  installFakeApi();

  renderApp("/nowhere");

  expect(screen.getByRole("heading", { name: "Page not found" })).toBeInTheDocument();
});

test("the project page links to its corpus", async () => {
  installFakeApi({ session: "valid", projects: [PROJECT] });
  const user = renderApp(`/projects/${PROJECT.id}`);

  await user.click(await screen.findByRole("link", { name: /corpus/i }));

  expect(await screen.findByRole("heading", { name: "Corpus" })).toBeInTheDocument();
  expect(location()).toBe(`/projects/${PROJECT.id}/corpus`);
  expect(await screen.findByText("No papers yet")).toBeInTheDocument();
});
