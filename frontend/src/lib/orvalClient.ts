import axios from 'axios';
import type { AxiosInstance, InternalAxiosRequestConfig, AxiosResponse, AxiosError } from 'axios';
import { API_CONFIG } from '../utils/constants';

/**
 * Custom HTTP client for Orval with enhanced error handling and interceptors
 */
export const orvalHttpClient: AxiosInstance = axios.create({
  baseURL: API_CONFIG.BASE_URL,
  timeout: API_CONFIG.TIMEOUT,
  headers: {
    'Content-Type': 'application/json',
    'Accept': 'application/json',
  },
});

// Request interceptor for adding request IDs and auth tokens
orvalHttpClient.interceptors.request.use(
  (config: InternalAxiosRequestConfig) => {
    // Add request ID for tracking
    const requestId = crypto.randomUUID();
    config.headers = config.headers || {};
    config.headers['X-Request-ID'] = requestId;
    
    // Add auth token if available (for future use)
    const token = localStorage.getItem('auth_token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    
    return config;
  },
  (error: AxiosError) => {
    return Promise.reject(error);
  }
);

// Response interceptor for error handling
orvalHttpClient.interceptors.response.use(
  (response: AxiosResponse) => {
    return response;
  },
  (error: AxiosError) => {
    // Transform error for consistent handling
    const enhancedError = {
      ...error,
      isNetworkError: !error.response,
      isClientError: error.response?.status && error.response.status >= 400 && error.response.status < 500,
      isServerError: error.response?.status && error.response.status >= 500,
      isAuthError: error.response?.status === 401 || error.response?.status === 403,
      isNotFoundError: error.response?.status === 404,
      isValidationError: error.response?.status === 422,
    };
    
    return Promise.reject(enhancedError);
  }
);

// Export the client instance for Orval to use
export default orvalHttpClient;
