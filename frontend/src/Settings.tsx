import { useState, type FormEvent } from "react";
import { ApiError, changePassword, updateMe, type Quota, type User } from "./api";

/** '12 of 30 used today · resets Jan 1, 4:00 PM' (초기화 시각은 사용자의 시간대로) */
function quotaText(q: Quota, period: string): string {
  const reset = new Date(q.resets_at).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  return q.limit === null ? `${q.used} used ${period} (no limit)` : `${q.used} of ${q.limit} used ${period} · resets ${reset}`;
}

const PLAN_TEXT: Record<User["plan"], string> = {
  free: "Free: 30 questions a day (Ask and Compare together) and 10 PDF uploads a month.",
  unlimited: "Unlimited: no limits on questions or uploads.",
};

/**
 * 내 계정 (Phase 11-3): 표시 이름, 비밀번호, 플랜.
 * 플랜 변경은 아직 화면에서 못 한다: 결제를 붙이기 전(클로즈 베타)에는 관리자가 바꾼다.
 */
export default function Settings({ user, onChanged, onClose }: {
  user: User;
  onChanged: (user: User) => void;
  onClose: () => void;
}) {
  const [name, setName] = useState(user.name ?? "");
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      setMessage(await work());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Cannot reach the server. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const saveName = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      onChanged(await updateMe(name));
      return "Name saved.";
    });
  };

  const savePassword = (e: FormEvent) => {
    e.preventDefault();
    run(async () => {
      onChanged(await changePassword(current, next));
      setCurrent("");
      setNext("");
      return "Password changed. You were signed out everywhere else.";
    });
  };

  return (
    <div className="modal-backdrop" role="presentation" onClick={onClose}>
      <div className="modal settings" role="dialog" aria-modal="true" aria-label="Account settings"
           onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>Account</h2>
          <button type="button" className="icon" aria-label="Close" onClick={onClose}>×</button>
        </div>

        <section>
          <h3>Profile</h3>
          <p className="hint">Email: {user.email}</p>
          <form className="row" onSubmit={saveName}>
            <input aria-label="Display name" placeholder="Display name" maxLength={80} value={name}
                   onChange={(e) => setName(e.target.value)} />
            <button type="submit" disabled={busy || name === (user.name ?? "")}>Save</button>
          </form>
          <p className="hint">Shown at the top right instead of your email.</p>
        </section>

        <section>
          <h3>Password</h3>
          <form className="stack" onSubmit={savePassword}>
            <input type="password" autoComplete="current-password" placeholder="Current password" required
                   value={current} onChange={(e) => setCurrent(e.target.value)} />
            <input type="password" autoComplete="new-password" placeholder="New password (at least 10 characters)"
                   required minLength={10} value={next} onChange={(e) => setNext(e.target.value)} />
            <button type="submit" disabled={busy}>Change password</button>
          </form>
        </section>

        <section>
          <h3>Plan</h3>
          <p>{PLAN_TEXT[user.plan]}</p>
          {user.usage && (
            <ul className="usage">
              <li>Questions: {quotaText(user.usage.question, "today")}</li>
              <li>PDF uploads: {quotaText(user.usage.upload, "this month")}</li>
            </ul>
          )}
          {user.plan === "free" && (
            <p className="hint">This is a closed beta: to change your plan, ask the owner.</p>
          )}
        </section>

        {message && <p className="hint" role="status">{message}</p>}
        {error && <p className="error" role="alert">{error}</p>}
      </div>
    </div>
  );
}
