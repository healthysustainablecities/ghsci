import { createRoot } from 'react-dom/client';
import App from './App.tsx';
import './index.css';
// Configure axios defaults directly
import axios from 'axios';

// Lightweight request id counter for diagnostics
let __reqId = 0;

// Set the base URL for all axios requests
axios.defaults.baseURL = 'http://localhost:8000';
axios.defaults.timeout = 300000;

// Add request interceptor for logging
axios.interceptors.request.use(
  config => {
    // Attach minimal metadata for timing/logging (kept out of headers)
    (config as any).__meta = {
      id: ++__reqId,
      start:
        typeof performance !== 'undefined' ? performance.now() : Date.now(),
    };
    const method = config.method?.toUpperCase() ?? 'GET';
    console.log(`🚀 [#${(config as any).__meta.id}] ${method} ${config.url}`);
    return config;
  },
  error => {
    console.error('❌ Request Error:', error);
    return Promise.reject(error);
  }
);

// Add response interceptor for logging
axios.interceptors.response.use(
  response => {
    const meta = (response.config as any).__meta;
    const durationMs = meta?.start
      ? Math.round(
          (typeof performance !== 'undefined'
            ? performance.now()
            : Date.now()) - meta.start
        )
      : undefined;
    const url = response.config.url;
    const method = response.config.method?.toUpperCase() ?? 'GET';
    const suffix = durationMs != null ? ` (${durationMs}ms)` : '';
    console.log(
      `✅ [#${meta?.id ?? '?'}] ${response.status} ${method} ${url}${suffix}`
    );
    return response;
  },
  error => {
    // React Query cancels in-flight requests on refetch/unmount. Axios surfaces this as a CanceledError.
    const cfg = error?.config ?? {};
    const meta = (cfg as any).__meta;
    const durationMs = meta?.start
      ? Math.round(
          (typeof performance !== 'undefined'
            ? performance.now()
            : Date.now()) - meta.start
        )
      : undefined;
    const url = cfg.url;
    const method = cfg.method?.toUpperCase() ?? 'GET';
    const isCanceled =
      (axios.isCancel && axios.isCancel(error)) ||
      error?.code === 'ERR_CANCELED' ||
      error?.name === 'CanceledError' ||
      error?.message === 'canceled';

    if (isCanceled) {
      const visibility =
        typeof document !== 'undefined' ? document.visibilityState : 'unknown';
      const suffix = durationMs != null ? ` after ${durationMs}ms` : '';
      // Log cancellations distinctly at info level with context (not as an error)
      console.info(
        `🟡 [#${meta?.id ?? '?'}] Canceled ${method} ${url}${suffix} (visibility: ${visibility})`,
        { code: error?.code, name: error?.name, message: error?.message }
      );
      return Promise.reject(error);
    }

    console.error(
      `❌ [#${meta?.id ?? '?'}] Response Error for ${method} ${url}${durationMs != null ? ` (${durationMs}ms)` : ''}`
    );
    if (error.response) {
      console.error('Response status:', error.response.status);
      console.error('Response data:', error.response.data);
    } else {
      console.error(error);
    }
    return Promise.reject(error);
  }
);

createRoot(document.getElementById('root')!).render(<App />);
