/**
 * Orval custom instance
 *
 * This uses the default axios instance configured in main.tsx
 * which already has baseURL, timeout, and interceptors set up.
 */
import type { AxiosRequestConfig } from 'axios';
import axios from 'axios';

/**
 * Custom instance for Orval that uses the default axios configuration.
 * The axios defaults are configured in main.tsx with baseURL, timeout, and interceptors.
 */
export const customInstance = <T>(config: AxiosRequestConfig): Promise<T> => {
  return axios.request<T>(config).then(({ data }) => data);
};

export default customInstance;
