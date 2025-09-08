import { CssBaseline } from '@mui/material';
import InitColorSchemeScript from '@mui/material/InitColorSchemeScript';
import { ThemeProvider } from '@mui/material/styles';
import { QueryClientProvider } from '@tanstack/react-query';
import { Route, BrowserRouter as Router, Routes } from 'react-router-dom';
import DashboardLayout from './components/layout/DashboardLayout';
import ApiDemo from './pages/ApiDemo';
import Settings from './pages/Settings';

import { GlobalErrorBoundary } from './components/common/GlobalErrorBoundary';
import { ToastProvider } from './components/common/toasts';
import { useSkipLink } from './hooks/useAccessibility';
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
              <Router>
                <Routes>
                  <Route path="/" element={<DashboardLayout />}>
                    <Route index element={<ApiDemo />} />
                    <Route path="settings" element={<Settings />} />
                  </Route>
                </Routes>
              </Router>
            </ToastProvider>
          </QueryClientProvider>
        </GlobalErrorBoundary>
      </ThemeProvider>
    </>
  );
}

export default App;
