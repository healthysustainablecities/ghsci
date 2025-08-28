import { BrowserRouter as Router, Routes, Route } from 'react-router-dom';
import { QueryClientProvider } from '@tanstack/react-query';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import { CssBaseline } from '@mui/material';
import DashboardLayout from './components/layout/DashboardLayout';
import ApiDemo from './pages/ApiDemo';
import Settings from './pages/Settings';
import ResultsMapDemo from './pages/ResultsMapDemo';

import { reactQueryClient } from './lib/queryClient';
import { GlobalErrorBoundary } from './components/common/GlobalErrorBoundary';
import { ToastProvider } from './components/common/toasts';
import { Logger } from './utils/logger';

// Create MUI theme with dark mode
const theme = createTheme({
  palette: {
    mode: 'dark',
  },
});

function App() {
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
    <GlobalErrorBoundary onError={handleGlobalError}>
      <ThemeProvider theme={theme}>
        <CssBaseline />
        <QueryClientProvider client={reactQueryClient}>
          <ToastProvider>
            <Router>
              <Routes>
                <Route path="/" element={<DashboardLayout />}>
                  <Route index element={<ApiDemo />} />
                  <Route path="settings" element={<Settings />} />
                  <Route path="results-map" element={<ResultsMapDemo />} />
                </Route>
              </Routes>
            </Router>
          </ToastProvider>
        </QueryClientProvider>
      </ThemeProvider>
    </GlobalErrorBoundary>
  );
}

export default App;