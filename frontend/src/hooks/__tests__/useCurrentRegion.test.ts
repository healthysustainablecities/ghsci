/**
 * Tests for useCurrentRegion hook
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useCurrentRegion } from '../useCurrentRegion';

// Mock the API function
jest.mock('../../generated/api', () => ({
  getSettingsEndpointApiV1SettingsGet: jest.fn(),
}));

const createWrapper = () => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
};

describe('useCurrentRegion', () => {
  it('should return current region from settings', async () => {
    const mockSettings = {
      meta: {
        currentRegion: 'test-region',
        activeProject: 'test-project-id',
      },
    };

    const { getSettingsEndpointApiV1SettingsGet } = require('../../generated/api');
    getSettingsEndpointApiV1SettingsGet.mockResolvedValue(mockSettings);

    const { result } = renderHook(() => useCurrentRegion(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.currentRegion).toBe('test-region');
    expect(result.current.error).toBeNull();
  });

  it('should handle null region', async () => {
    const mockSettings = {
      meta: {
        currentRegion: null,
        activeProject: 'test-project-id',
      },
    };

    const { getSettingsEndpointApiV1SettingsGet } = require('../../generated/api');
    getSettingsEndpointApiV1SettingsGet.mockResolvedValue(mockSettings);

    const { result } = renderHook(() => useCurrentRegion(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.currentRegion).toBeNull();
  });
});
