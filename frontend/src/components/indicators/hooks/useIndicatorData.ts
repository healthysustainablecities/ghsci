import { useGetSettingsEndpointApiV1SettingsGet, useListIndicatorsApiV1IndicatorsGet } from '../../../generated/api';
import type { IndicatorData, RegionConfig } from '../types';

export function useIndicatorData(): IndicatorData {
  const {
    data: indicatorsResponse,
    isLoading: isLoadingIndicators,
    error: indicatorsError
  } = useListIndicatorsApiV1IndicatorsGet();

  const {
    data: settingsResponse,
    isLoading: isLoadingSettings,
    error: settingsError
  } = useGetSettingsEndpointApiV1SettingsGet();

  const indicators = indicatorsResponse || [];
  const region = settingsResponse?.config?.region as RegionConfig | null;
  const placeName = region?.place || region?.place_name || 'Turin, Italy';

  return {
    indicators,
    region,
    placeName,
    isLoading: isLoadingIndicators || isLoadingSettings,
    error: indicatorsError || settingsError,
  };
}
