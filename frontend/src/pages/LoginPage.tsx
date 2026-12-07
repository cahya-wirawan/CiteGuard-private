import { useMutation } from "@tanstack/react-query";
import { AlertCircle } from "lucide-react";
import { type FormEvent, type ReactNode, useState } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router";

import { type LoginState, useAuthConfig, useCurrentUser, useSetUser } from "@/auth/session";
import { PageTitle } from "@/components/AppShell";
import { LoadingState } from "@/components/states";
import { ThemeToggle } from "@/components/ThemeToggle";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, describeError } from "@/lib/api";

/** Codes the Google callback appends as /login?error=… (TDD §8). */
const GOOGLE_ERRORS: Record<string, string> = {
  google_login_failed: "Google login did not complete. Please try again.",
  email_not_verified: "Your Google account's email address is not verified.",
  email_in_use: "This email address already belongs to another CiteGuard account.",
};

export function AuthLayout({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <main className="relative flex min-h-svh flex-col items-center justify-center gap-8 px-4 py-12">
      <PageTitle title={title} />
      <ThemeToggle className="absolute top-4 right-4" />
      <div className="text-center">
        <p className="font-serif text-4xl font-semibold tracking-tight">CiteGuard</p>
        <p className="mt-2 font-serif text-lg text-muted-foreground italic">
          Every claim, checked against the paper it cites.
        </p>
      </div>
      <div className="w-full max-w-sm">{children}</div>
      <p className="flex gap-4 text-xs text-muted-foreground">
        <Link to="/" className="rounded-sm underline underline-offset-4 hover:text-foreground">
          What CiteGuard does
        </Link>
        <span>Version {__APP_VERSION__}</span>
      </p>
    </main>
  );
}

export function FormError({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <Alert variant="destructive">
      <AlertCircle aria-hidden />
      <AlertDescription>{message}</AlertDescription>
    </Alert>
  );
}

function safeRedirect(from: string | undefined): string {
  // Only paths inside the app, never "//other.host".
  return from && from.startsWith("/") && !from.startsWith("//") ? from : "/projects";
}

export function LoginPage() {
  const location = useLocation();
  const [params] = useSearchParams();
  const { data: user } = useCurrentUser();
  const config = useAuthConfig();
  const target = safeRedirect((location.state as LoginState | null)?.from);

  if (user) return <Navigate to={target} replace />;

  const googleError = params.get("error");
  return (
    <AuthLayout title="Log in">
      <Card>
        <CardHeader>
          <CardTitle>
            <h1>Log in</h1>
          </CardTitle>
          <CardDescription>Open your thesis projects.</CardDescription>
        </CardHeader>
        <CardContent className="grid gap-4">
          {googleError && (
            <FormError message={GOOGLE_ERRORS[googleError] ?? "Login failed. Please try again."} />
          )}
          {config.isPending && <LoadingState />}
          {config.isError && <FormError message={describeError(config.error)} />}
          {config.data?.auth_mode === "dev" && (
            <DevLoginForm loginUrl={config.data.login_url} target={target} />
          )}
          {config.data?.auth_mode === "prod" && (
            <Button asChild size="lg">
              {/* A full page load: the API redirects to Google and back. */}
              <a href={config.data.login_url}>Continue with Google</a>
            </Button>
          )}
        </CardContent>
      </Card>
    </AuthLayout>
  );
}

function DevLoginForm({ loginUrl, target }: { loginUrl: string; target: string }) {
  const setUser = useSetUser();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const login = useMutation({
    mutationFn: () => api.login(loginUrl, email, password),
    onSuccess: setUser,
  });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    login.mutate();
  };

  if (login.isSuccess) return <Navigate to={target} replace />;

  const error =
    login.error instanceof ApiError && login.error.code === "invalid_credentials"
      ? "The email or password is wrong."
      : login.error && describeError(login.error);

  return (
    <form className="grid gap-4" onSubmit={submit} noValidate>
      <FormError message={error || null} />
      <div className="grid gap-2">
        <Label htmlFor="email">Email</Label>
        <Input
          id="email"
          type="email"
          autoComplete="username"
          required
          value={email}
          onChange={(event) => setEmail(event.target.value)}
        />
      </div>
      <div className="grid gap-2">
        <Label htmlFor="password">Password</Label>
        <Input
          id="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(event) => setPassword(event.target.value)}
        />
      </div>
      <Button type="submit" disabled={login.isPending || !email || !password}>
        {login.isPending ? "Logging in…" : "Log in"}
      </Button>
      <p className="text-center text-sm text-muted-foreground">
        No account yet?{" "}
        <Link to="/register" className="text-primary underline underline-offset-4 hover:decoration-2">
          Register
        </Link>
      </p>
    </form>
  );
}
