import { QueryClientProvider } from "@tanstack/react-query";
import { useState } from "react";
import { BrowserRouter, Navigate, Route, Routes } from "react-router";
import { createQueryClient } from "./api/queryClient";
import { LoginPage } from "./auth/LoginPage";
import { RequireAuth } from "./auth/RequireAuth";
import { AppShell } from "./layout/AppShell";
import { AuditLogPage } from "./pages/AuditLogPage";
import { AutonomyPage } from "./pages/AutonomyPage";
import { LessonsPage } from "./pages/LessonsPage";
import { CampaignsPage } from "./pages/CampaignsPage";
import { ContactsPage } from "./pages/ContactsPage";
import { ImportLeadsPage } from "./pages/ImportLeadsPage";
import { MailboxesPage } from "./pages/MailboxesPage";
import { MessagesPage } from "./pages/MessagesPage";
import { OverviewPage } from "./pages/OverviewPage";
import { ResultsPage } from "./pages/ResultsPage";
import { ReviewQueuePage } from "./pages/ReviewQueuePage";
import { SettingsPage } from "./pages/SettingsPage";
import { SuppressionPage } from "./pages/SuppressionPage";

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        element={
          <RequireAuth>
            <AppShell />
          </RequireAuth>
        }
      >
        <Route index element={<OverviewPage />} />
        <Route path="review" element={<ReviewQueuePage />} />
        <Route path="messages" element={<MessagesPage />} />
        <Route path="autonomy" element={<AutonomyPage />} />
        <Route path="lessons" element={<LessonsPage />} />
        <Route path="contacts" element={<ContactsPage />} />
        <Route path="contacts/import" element={<ImportLeadsPage />} />
        <Route path="campaigns" element={<CampaignsPage />} />
        <Route path="mailboxes" element={<MailboxesPage />} />
        <Route path="suppression" element={<SuppressionPage />} />
        <Route path="results" element={<ResultsPage />} />
        <Route path="audit" element={<AuditLogPage />} />
        <Route path="settings" element={<SettingsPage />} />
      </Route>
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

export function App() {
  const [queryClient] = useState(createQueryClient);
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </QueryClientProvider>
  );
}
