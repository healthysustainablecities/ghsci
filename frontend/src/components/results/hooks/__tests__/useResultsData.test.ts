/**
 * Tests for useResultsData hook region filtering
 */
import { renderHook, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useResultsData } from '../useResultsData';
import type { ResultItem } from '../../../../generated/api';

// Mock the API function
jest.mock('../../../../generated/api', () => ({
  useListResultsApiV1ResultsGet: jest.fn(),
  useListIndicatorsApiV1IndicatorsGet: jest.fn(),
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

const mockResults: ResultItem[] = [
  {
    job_id: 'job1',
    name: 'test1',
    path: '/output/las_palmas/indicators/test1.tif',
    type: 'raster',
    metadata: { region: 'las_palmas' },
  } as ResultItem,
  {
    job_id: 'job2',
    name: 'test2',
    path: '/output/turin/indicators/test2.tif',
    type: 'raster',
    metadata: { region: 'turin' },
  } as ResultItem,
  {
    job_id: 'job3',
    name: 'test3',
    path: '/output/las_palmas/indicators/test3.tif',
    type: 'vector',
    metadata: {},
  } as ResultItem,
];

describe('useResultsData region filtering', () => {
  it('should filter results by sanitized region name', async () => {
    const { useListResultsApiV1ResultsGet } = require('../../../../generated/api');
    useListResultsApiV1ResultsGet.mockReturnValue({
      data: mockResults,
      isLoading: false,
      error: null,
      refetch: jest.fn(),
    });

    const { result } = renderHook(() => useResultsData({ region: 'Las Palmas' }), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    // Should filter to only las_palmas results (both metadata and path-based)
    expect(result.current.results).toHaveLength(2);
    expect(result.current.results[0].job_id).toBe('job1');
    expect(result.current.results[1].job_id).toBe('job3');
  });

  it('should handle different region name formats', async () => {
    const { useListResultsApiV1ResultsGet } = require('../../../../generated/api');
    useListResultsApiV1ResultsGet.mockReturnValue({
      data: mockResults,
      isLoading: false,
      error: null,
      refetch: jest.fn(),
    });

    const { result } = renderHook(() => useResultsData({ region: 'las_palmas' }), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    // Should work with already sanitized region name
    expect(result.current.results).toHaveLength(2);
  });

  it('should return all results when no region filter', async () => {
    const { useListResultsApiV1ResultsGet } = require('../../../../generated/api');
    useListResultsApiV1ResultsGet.mockReturnValue({
      data: mockResults,
      isLoading: false,
      error: null,
      refetch: jest.fn(),
    });

    const { result } = renderHook(() => useResultsData(), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(result.current.isLoading).toBe(false);
    });

    expect(result.current.results).toHaveLength(3);
  });
});
