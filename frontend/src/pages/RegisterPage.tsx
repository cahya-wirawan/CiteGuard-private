import { useMutation } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { Link, Navigate } from "react-router";

import { useAuthConfig, useCurrentUser, useSetUser } from "@/auth/session";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { ApiError, api, describeError } from "@/lib/api";
import { AuthLayout, FormError } from "@/pages/LoginPage";

const MIN_PASSWORD = 8;
const MAX_PASSWORD = 128;

/** Local accounts exist only in dev mode; in prod mode this page sends you to /login. */
export function RegisterPage() {
  const { data: user } = useCurrentUser();
  const config = useAuthConfig();
  const setUser = useSetUser();
  const [email, setEmail] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [tooShort, setTooShort] = useState(false);
  const register = useMutation({
    mutationFn: () => api.register(email, password, displayName.trim()),
    onSuccess: setUser,
  });

  if (user || register.isSuccess) return <Navigate to="/projects" replace />;
  if (config.data?.auth_mode === "prod") return <Navigate to="/login" replace />;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (password.length < MIN_PASSWORD) {
      setTooShort(true);
      return;
    }
    setTooShort(false);
    register.mutate();
  };

  const error = tooShort
    ? `The password needs at least ${MIN_PASSWORD} characters.`
    : register.error instanceof ApiError && register.error.code === "duplicate_email"
      ? "This email is already registered. Log in instead."
      : register.error && describeError(register.error);

  return (
    <AuthLayout title="Create an account">
      <Card>
        <CardHeader>
          <CardTitle>
            <h1>Create an account</h1>
          </CardTitle>
          <CardDescription>A local account for development.</CardDescription>
        </CardHeader>
        <CardContent>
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
              <Label htmlFor="display-name">Name (optional)</Label>
              <Input
                id="display-name"
                autoComplete="name"
                maxLength={100}
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                autoComplete="new-password"
                required
                minLength={MIN_PASSWORD}
                maxLength={MAX_PASSWORD}
                aria-describedby="password-hint"
                aria-invalid={tooShort || undefined}
                value={password}
                onChange={(event) => setPassword(event.target.value)}
              />
              <p id="password-hint" className="text-xs text-muted-foreground">
                {MIN_PASSWORD} to {MAX_PASSWORD} characters.
              </p>
            </div>
            <Button type="submit" disabled={register.isPending || !email || !password}>
              {register.isPending ? "Creating account…" : "Create account"}
            </Button>
            <p className="text-center text-sm text-muted-foreground">
              Already registered?{" "}
              <Link to="/login" className="text-primary underline underline-offset-4 hover:decoration-2">
                Log in
              </Link>
            </p>
          </form>
        </CardContent>
      </Card>
    </AuthLayout>
  );
}
