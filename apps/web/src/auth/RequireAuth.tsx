import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";
import { useMe } from "../api/auth";

export function RequireAuth({ children }: { children: ReactNode }) {
  const me = useMe();
  const location = useLocation();
  if (me.isPending) return <p className="page-status">Loading…</p>;
  if (me.isError) {
    return (
      <p role="alert" className="alert alert-danger">
        Can't reach the server: {me.error.message}
      </p>
    );
  }
  if (me.data === null) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  return <>{children}</>;
}
