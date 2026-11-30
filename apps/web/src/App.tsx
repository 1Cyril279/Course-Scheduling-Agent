import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth/AuthContext";
import Shell from "./components/Shell";
import LoginPage from "./pages/LoginPage";
const DashboardPage = lazy(() => import("./pages/DashboardPage"));
const DataPage = lazy(() => import("./pages/DataPage"));
const ImportPage = lazy(() => import("./pages/ImportPage"));
const RulesPage = lazy(() => import("./pages/RulesPage"));
const SchedulePage = lazy(() => import("./pages/SchedulePage"));
const VersionsPage = lazy(() => import("./pages/VersionsPage"));
const WalkingPage = lazy(() => import("./pages/WalkingPage"));
const WorkbenchPage = lazy(() => import("./pages/WorkbenchPage"));
const AIProvidersPage = lazy(() => import("./pages/AIProvidersPage"));
const AIImportPanel = lazy(() => import("./pages/AIImportPanel"));
const AccountsPage = lazy(() => import("./pages/AccountsPage"));
const AccountSecurityPage = lazy(() => import("./pages/AccountSecurityPage"));

function ProtectedApp() {
  const { user, loading } = useAuth();
  if (loading) return <div className="app-loading">正在恢复会话…</div>;
  if (!user) return <LoginPage />;
  if (user.must_change_password) return <Suspense fallback={<div className="app-loading">正在加载个人安全…</div>}><AccountSecurityPage forced /></Suspense>;
  const can = (...permissions: string[]) =>
    user.permissions.includes("*") ||
    permissions.some((permission) => user.permissions.includes(permission));
  return (
    <Shell>
      <Suspense fallback={<div className="page skeleton" aria-label="正在加载页面" />}><Routes>
        <Route
          path="/"
          element={
            can("data.view") ? (
              <DashboardPage />
            ) : (
              <Navigate
                to={
                  can(
                    "schedule.view.all",
                    "schedule.view.own",
                    "schedule.view.published",
                  )
                    ? "/workbench"
                    : "/account/security"
                }
                replace
              />
            )
          }
        />
        <Route
          path="/accounts"
          element={
            can("account.manage", "role.manage", "account.audit.view") ? (
              <AccountsPage />
            ) : (
              <Navigate to="/" replace />
            )
          }
        />
        <Route path="/account/security" element={<AccountSecurityPage />} />
        <Route
          path="/data"
          element={
            can("data.view") ? <DataPage /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/imports"
          element={
            can("data.manage") ? <ImportPage /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/ai-schedule"
          element={
            can("ai.convert") ? <AIImportPanel /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/ai-settings"
          element={
            can("ai.provider.personal.manage") ? (
              <AIProvidersPage />
            ) : (
              <Navigate to="/" replace />
            )
          }
        />
        <Route
          path="/walking"
          element={
            can("data.manage") ? <WalkingPage /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/rules"
          element={
            can("rules.manage") ? <RulesPage /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/schedule"
          element={
            can("schedule.run") ? <SchedulePage /> : <Navigate to="/" replace />
          }
        />
        <Route
          path="/workbench"
          element={
            can(
              "schedule.view.all",
              "schedule.view.own",
              "schedule.view.published",
            ) ? (
              <WorkbenchPage />
            ) : (
              <Navigate to="/" replace />
            )
          }
        />
        <Route
          path="/workbench/:versionId"
          element={
            can(
              "schedule.view.all",
              "schedule.view.own",
              "schedule.view.published",
            ) ? (
              <WorkbenchPage />
            ) : (
              <Navigate to="/" replace />
            )
          }
        />
        <Route
          path="/versions"
          element={
            can("schedule.publish", "report.export") ? (
              <VersionsPage />
            ) : (
              <Navigate to="/" replace />
            )
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes></Suspense>
    </Shell>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <ProtectedApp />
    </AuthProvider>
  );
}
