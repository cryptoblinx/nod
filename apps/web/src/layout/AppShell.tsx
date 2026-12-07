import { NavLink, Outlet } from "react-router";
import { useLogout, useMe } from "../api/auth";
import { useControl } from "../api/control";
import { PauseControl } from "./PauseControl";

export function AppShell() {
  const me = useMe();
  const control = useControl();
  const logout = useLogout();
  const paused = control.data?.global_pause ?? false;
  return (
    <div className="shell" data-paused={paused || undefined}>
      <header className="topbar">
        <span className="brand">nod</span>
        <nav className="nav" aria-label="Main">
          <NavLink to="/" end>
            Overview
          </NavLink>
          <NavLink to="/review">Review</NavLink>
          <NavLink to="/messages">Messages</NavLink>
          <NavLink to="/autonomy">Autonomy</NavLink>
          <NavLink to="/lessons">Lessons</NavLink>
          <NavLink to="/contacts">Contacts</NavLink>
          <NavLink to="/campaigns">Campaigns</NavLink>
          <NavLink to="/mailboxes">Mailboxes</NavLink>
          <NavLink to="/suppression">Suppression</NavLink>
          <NavLink to="/results">Results</NavLink>
          <NavLink to="/audit">Audit log</NavLink>
          <NavLink to="/settings">Settings</NavLink>
        </nav>
        <div className="topbar-end">
          <PauseControl />
          <span className="who mono">{me.data?.username}</span>
          <button
            className="btn btn-quiet"
            type="button"
            onClick={() => logout.mutate()}
            disabled={logout.isPending}
          >
            Sign out
          </button>
        </div>
      </header>
      <main className="page">
        <Outlet />
      </main>
    </div>
  );
}
