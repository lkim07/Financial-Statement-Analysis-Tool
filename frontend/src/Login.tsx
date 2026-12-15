import { useState, type FormEvent } from "react";
import { ApiError, login, signup, type User } from "./api";

/** 초대 코드 입력 모양: 글자와 숫자만 받고, 네 글자마다 붙임표를 자동으로 (붙임표는 쳐도 무시한다). 'gkuhrrr4' -> 'GKUH-RRR4' */
const formatInviteCode = (value: string) =>
  (value.toUpperCase().replace(/[^A-Z0-9]/g, "").slice(0, 12).match(/.{1,4}/g) ?? []).join("-");

/** 로그인과 가입 (클로즈 베타: 가입에는 초대 코드가 필요하다, docs/design/auth.md). */
export default function Login({ onSignedIn }: { onSignedIn: (user: User) => void }) {
  const [mode, setMode] = useState<"signin" | "signup">("signin");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const user = mode === "signin" ? await login(email, password) : await signup(email, password, code, name);
      onSignedIn(user);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Cannot reach the server. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const switchTo = (m: "signin" | "signup") => {
    setMode(m);
    setError(null);
  };

  return (
    <div className="login-page">
      <form className="login-card" onSubmit={submit}>
        <h1>Evidence-Based Financial Report Analyst</h1>
        <div className="login-tabs" role="tablist">
          <button type="button" role="tab" aria-selected={mode === "signin"} className={mode === "signin" ? "active" : ""}
                  onClick={() => switchTo("signin")}>Sign in</button>
          <button type="button" role="tab" aria-selected={mode === "signup"} className={mode === "signup" ? "active" : ""}
                  onClick={() => switchTo("signup")}>Create account</button>
        </div>
        <label>
          Email
          <input type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </label>
        <label>
          Password
          {/* autoComplete: 비밀번호 관리자가 로그인에는 저장된 것을, 가입에는 새 비밀번호를 제안한다 */}
          <input type="password" autoComplete={mode === "signin" ? "current-password" : "new-password"} required
                 minLength={mode === "signup" ? 10 : undefined} value={password}
                 onChange={(e) => setPassword(e.target.value)} />
        </label>
        {mode === "signup" && (
          <>
            <p className="hint">At least 10 characters.</p>
            <label>
              Name <span className="hint">(optional)</span>
              <input autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
            </label>
            <label>
              Invite code
              <input required placeholder="XXXX-XXXX-XXXX" autoComplete="off" spellCheck={false} value={code}
                     inputMode="text" maxLength={14} onChange={(e) => setCode(formatInviteCode(e.target.value))} />
            </label>
            <p className="hint">This is a closed beta. Ask the owner for an invite code.</p>
          </>
        )}
        {error && <p className="error" role="alert">{error}</p>}
        <button type="submit" className="primary" disabled={busy}>
          {busy ? "…" : mode === "signin" ? "Sign in" : "Create account"}
        </button>
        {mode === "signin" && <p className="hint">Forgot your password? Ask the owner to reset it.</p>}
      </form>
    </div>
  );
}