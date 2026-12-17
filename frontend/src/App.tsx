import { BrowserRouter, Route, Routes } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { Layout } from './components/Layout';
import { LandingPage } from './pages/LandingPage';
import { OverviewPage } from './pages/OverviewPage';
import { ProgrammerWorkspacePage } from './pages/ProgrammerWorkspacePage';
import { ValidationInvestigationPage } from './pages/ValidationInvestigationPage';
import { ProblemSetterPage } from './pages/ProblemSetterPage';
import { MistakeMemoryPage } from './pages/MistakeMemoryPage';
import { HistoryPage } from './pages/HistoryPage';
import { SettingsPage } from './pages/SettingsPage';
import { VerifyOtpPage } from './pages/VerifyOtpPage';
import { PublicStatusPage } from './pages/PublicStatusPage';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 10_000,
      refetchOnWindowFocus: false,
    },
  },
});

function RootRoute() {
  const host = typeof window !== 'undefined' ? window.location.hostname.toLowerCase() : '';
  if (host === 'codedna.in' || host === 'www.codedna.in') {
    return <LandingPage />;
  }
  if (host === 'status.codedna.in') {
    return <PublicStatusPage />;
  }
  return <OverviewPage />;
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Layout>
          <Routes>
            <Route path="/landing" element={<LandingPage />} />
            <Route path="/" element={<RootRoute />} />
            <Route path="/workspace" element={<ProgrammerWorkspacePage />} />
            <Route path="/validation" element={<ValidationInvestigationPage />} />
            <Route path="/problem-setter" element={<ProblemSetterPage />} />
            <Route path="/mistakes" element={<MistakeMemoryPage />} />
            <Route path="/history" element={<HistoryPage />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/verify-email" element={<VerifyOtpPage />} />
            <Route path="/login" element={null} />
            <Route path="/register" element={null} />
            <Route path="/forgot-password" element={null} />
          </Routes>
        </Layout>
      </BrowserRouter>
    </QueryClientProvider>
  );
}

export default App;
