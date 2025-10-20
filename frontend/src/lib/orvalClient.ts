/**
 * Orval custom instance
 *
 * This uses the default axios instance configured in main.tsx
 * which already has baseURL, timeout, and interceptors set up.
 * It also strips the /api/v1 prefix from paths since the OpenAPI spec
 * includes it but our axios baseURL doesn't.
 */
import type { AxiosRequestConfig } from 'axios';
import axios from 'axios';

/**
 * Custom instance for Orval that uses the default axios configuration.
 * The axios defaults are configured in main.tsx with baseURL, timeout, and interceptors.
 * This also strips the /api/v1 prefix from paths to avoid double paths.
 */
export const customInstance = <T>(config: AxiosRequestConfig): Promise<T> => {
  // Strip /api/v1 prefix from the URL if it exists
  if (config.url && config.url.startsWith('/api/v1')) {
    config.url = config.url.replace('/api/v1', '');
  }

  return axios.request<T>(config).then(({ data }) => data);
};

export default customInstance;
