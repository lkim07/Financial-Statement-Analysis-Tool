import { useCallback, useEffect, useState } from "react";
import "./App.css";
import App from "./App";
import { getMe, logout, setUnauthorizedHandler, type User } from "./api";
import Login from "./Login";

/**
 * 로그인했으면 앱을, 아니면 로그인 화면을 (Phase 11-3).
 * 처음 열 때 GET /me로 세션 쿠키가 아직 유효한지 묻는다. 쿠키는 HttpOnly라서 화면(JavaScript)은 쿠키를
 * 직접 볼 수 없다: 서버에 물어보는 것이 유일한 방법이다.
 * 어떤 요청이든 401이 오면(세션 만료, 다른 곳에서 비밀번호 재설정) 로그인 화면으로 돌아간다.
 */
export default function AuthGate() {
  const [user, setUser] = useState<User | null | undefined>(undefined); // undefined = 아직 확인 중
  const [offline, setOffline] = useState(false);

  const check = useCallback(() => {
    getMe()
      .then((u) => { setUser(u); setOffline(false); })
      .catch(() => setOffline(true)); // 서버에 닿지 않음: 로그인 화면이 아니라 '연결 안 됨'을 보여 준다
  }, []);

  useEffect(() => {
    check();
    setUnauthorizedHandler(() => setUser(null));
    return () => setUnauthorizedHandler(null);
  }, [check]);

  const signOut = async () => {
    try {
      await logout();
    } finally {
      setUser(null);
    }
  };

  if (offline) {
    return (
      <div className="login-page">
        <p className="error">Cannot reach the API server.</p>
        <button type="button" onClick={check}>Try again</button>
      </div>
    );
  }
  if (user === undefined) return <div className="login-page"><p className="hint">Loading…</p></div>;
  if (user === null) return <Login onSignedIn={setUser} />;
  // key: 다른 사람으로 다시 로그인하면 앱 상태를 처음부터 (앞 사람의 답이 남지 않게)
  return <App key={user.id} user={user} onSignOut={signOut} onUserChange={setUser} />;
}