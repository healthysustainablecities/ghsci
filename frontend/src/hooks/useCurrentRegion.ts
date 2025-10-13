/**
 * Hook to fetch the current project region from settings
 */
import { useQuery } from '@tanstack/react-query';
import { getSettingsEndpointApiV1SettingsGet } from '../generated/api';

export interface UseCurrentRegionReturn {
  /** Current region name from project config */
  currentRegion: string | null;
  /** Loading state */
  isLoading: boolean;
  /** Error state */
  error: Error | null;
  /** Refetch function */
  refetch: () => void;
}

/**
 * Hook to get the current project region from settings
 */
export function useCurrentRegion(): UseCurrentRegionReturn {
  const {
    data: settings,
    isLoading,
    error,
    refetch,
  } = useQuery({
    queryKey: ['settings'],
    queryFn: () => getSettingsEndpointApiV1SettingsGet(),
    staleTime: 5 * 60 * 1000, // 5 minutes
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const currentRegion = (settings?.meta?.currentRegion as string) || null;

  return {
    currentRegion,
    isLoading,
    error: error as Error | null,
    refetch,
  };
}
