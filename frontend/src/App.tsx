import { CssBaseline } from '@mui/material';
import InitColorSchemeScript from '@mui/material/InitColorSchemeScript';
import { ThemeProvider } from '@mui/material/styles';
import { QueryClientProvider } from '@tanstack/react-query';
import { Route, BrowserRouter as Router, Routes } from 'react-router-dom';
import DashboardLayout from './components/layout/DashboardLayout';
import IndicatorsHub from './pages/IndicatorsHub';
import ResultsHub from './pages/ResultsHub';
import Settings from './pages/Settings';

import { FeatureErrorBoundary } from './components/common/FeatureErrorBoundary';
import { GlobalErrorBoundary } from './components/common/GlobalErrorBoundary';
import { LoadingOverlay } from './components/common/loading';
import { ToastProvider } from './components/common/toasts';
import ProjectGate from './components/projects/ProjectGate';
import { ProjectTransitionProvider } from './contexts/ProjectTransitionProvider';
import { useSkipLink } from './hooks/useAccessibility';
import { useProjectTransition } from './hooks/useProjectTransition';
import { reactQueryClient } from './lib/queryClient';
import { appTheme } from './theme/appTheme';
import { Logger } from './utils/logger';

function App() {
  // Add skip link for accessibility
  useSkipLink('main-content', 'Skip to main content');

  // Global error handler for the error boundary
  const handleGlobalError = (error: Error, errorInfo: React.ErrorInfo) => {
    Logger.error('Global React Error Boundary triggered', error, {
      component: 'App',
      errorInfo: {
        componentStack: errorInfo.componentStack,
      },
      url: window.location.href,
      userAgent: navigator.userAgent,
    });

    // In production, you could send this to an error reporting service
    // e.g., Sentry, LogRocket, etc.
  };

  return (
    <>
      {/* Must be before main app markup to avoid flicker when toggling modes */}
      <InitColorSchemeScript attribute="class" defaultMode="dark" />
      <ThemeProvider
        theme={appTheme}
        defaultMode="dark"
        disableTransitionOnChange
        noSsr
      >
        <CssBaseline />
        <GlobalErrorBoundary onError={handleGlobalError}>
          <QueryClientProvider client={reactQueryClient}>
            <ToastProvider>
              <ProjectTransitionProvider>
                <AppWithOverlay />
              </ProjectTransitionProvider>
            </ToastProvider>
          </QueryClientProvider>
        </GlobalErrorBoundary>
      </ThemeProvider>
    </>
  );
}

export default App;

function AppWithOverlay() {
  const { isTransitioning, label } = useProjectTransition();
  return (
    <Router>
      <ProjectGate>
        <Routes>
          <Route path="/" element={<DashboardLayout />}>
            <Route
              index
              element={
                <FeatureErrorBoundary feature="Indicators">
                  <IndicatorsHub />
                </FeatureErrorBoundary>
              }
            />
            <Route
              path="results"
              element={
                <FeatureErrorBoundary feature="Results">
                  <ResultsHub />
                </FeatureErrorBoundary>
              }
            />
            <Route
              path="settings"
              element={
                <FeatureErrorBoundary feature="Settings">
                  <Settings />
                </FeatureErrorBoundary>
              }
            />
          </Route>
        </Routes>
      </ProjectGate>
      <LoadingOverlay open={isTransitioning} message={label ?? 'Working...'} />
    </Router>
  );
}
