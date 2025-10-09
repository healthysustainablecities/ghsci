import { useMemo } from 'react';
import { useGetSettingsEndpointApiV1SettingsGet } from '../generated/api';

interface SettingsMeta {
  needsSetup?: boolean;
  activeProject?: string;
  configFile?: string;
  projectsRoot?: string;
}

interface SettingsResponseData {
  config?: Record<string, any>;
  jsonSchema?: Record<string, any>;
  meta?: SettingsMeta;
}

interface ProjectGateState {
  isLoading: boolean;
  isError: boolean;
  needsSetup: boolean;
  activeProject?: string;
  settingsData: SettingsResponseData | null;
}

/**
 * Custom hook for project gate logic
 * Provides memoized project state and settings data
 */
export function useProjectGate(): ProjectGateState {
  const { data, isLoading, isError } = useGetSettingsEndpointApiV1SettingsGet();

  // Memoize the settings data to prevent unnecessary re-renders
  // data is already the unwrapped response from customInstance
  const settingsData = useMemo(() => {
    if (!data) return null;
    return data as SettingsResponseData;
  }, [data]);

  // Memoize the needsSetup calculation
  const needsSetup = useMemo(() => {
    if (!settingsData?.meta) return true;
    return Boolean(settingsData.meta.needsSetup) || !settingsData.meta.activeProject;
  }, [settingsData?.meta]);

  // Memoize the active project for potential future use
  const activeProject = useMemo(() => {
    return settingsData?.meta?.activeProject;
  }, [settingsData?.meta?.activeProject]);

  return {
    isLoading,
    isError,
    needsSetup,
    activeProject,
    settingsData,
  };
}
