import { PlayCircleOutline as PlayCircleOutlineIcon } from '@mui/icons-material';
import { Box, IconButton, Stack, Tooltip, Typography } from '@mui/material';
import React, { useCallback, useState } from 'react';

import type { IndicatorSchema } from '../../generated/api';
import { useGetSettingsEndpointApiV1SettingsGet, useListIndicatorsApiV1IndicatorsGet } from '../../generated/api';
import IndicatorList from './IndicatorList';
import SettingsDialog from './SettingsDialog';

interface IndicatorManagerProps {
  onAddTask?: ((indicatorId: string, place: string) => void) | null;
}

export default function IndicatorManager({
  onAddTask,
}: IndicatorManagerProps) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [settingsDialogOpen, setSettingsDialogOpen] = useState(false);
  const [settingsIndicator, setSettingsIndicator] =
    useState<IndicatorSchema | null>(null);

  const {
    data: indicatorsResponse,
    isLoading: isLoadingIndicators,
    error: indicatorsError,
  } = useListIndicatorsApiV1IndicatorsGet();

  const {
    data: settingsResponse,
    isLoading: isLoadingSettings,
    error: settingsError,
  } = useGetSettingsEndpointApiV1SettingsGet();

  // Extract indicators from AxiosResponse
  const indicators = indicatorsResponse || [];

  // Extract region and place name from settings
  const region = (settingsResponse?.config?.region as any) || null;
  const placeName = region?.place || region?.place_name || 'Turin, Italy'; // Use the actual configured place

  // Set all indicators selected by default when they load (once)
  React.useEffect(() => {
    if (indicators.length === 0) return;
    if (selectedIds.length > 0) return;

    const next = indicators.map(ind => ind.id);
    // Avoid setting if already equal (defensive against identity changes)
    const same =
      selectedIds.length === next.length &&
      selectedIds.every((id, i) => id === next[i]);
    if (!same) {
      setSelectedIds(next);
    }
  }, [indicators, selectedIds.length]);

  const handleSelectionChange = useCallback(
    (indicatorId: string, selected: boolean) => {
      setSelectedIds(prev =>
        selected
          ? [...prev, indicatorId]
          : prev.filter(id => id !== indicatorId)
      );
    },
    []
  );

  const handleSelectAll = useCallback(() => {
    setSelectedIds(indicators.map(ind => ind.id));
  }, [indicators]);

  const handleSelectNone = useCallback(() => {
    setSelectedIds([]);
  }, []);

  const handleSettings = useCallback((indicator: IndicatorSchema) => {
    setSettingsIndicator(indicator);
    setSettingsDialogOpen(true);
  }, []);

  const handleCloseSettings = useCallback(() => {
    setSettingsDialogOpen(false);
    setSettingsIndicator(null);
  }, []);

  const handleSaveSettings = useCallback(
    (parameters: Record<string, unknown>) => {
      // TODO: Implement parameter saving
      console.log('Saving parameters:', parameters);
      handleCloseSettings();
    },
    [handleCloseSettings]
  );

  const handleRunIndicator = useCallback(
    async (indicator: IndicatorSchema) => {
      if (!region) return;

      // Just call the callback - let the parent handle the API call
      if (onAddTask) {
        onAddTask(indicator.id, placeName);
      }
    },
    [region, placeName, onAddTask]
  );

  const handleRunSelected = useCallback(async () => {
    if (!region || selectedIds.length === 0) return;

    // Just call the callback for all selected indicators - let the parent handle the API calls
    if (onAddTask) {
      selectedIds.forEach(indicatorId => {
        onAddTask(indicatorId, placeName);
      });
    }
  }, [region, placeName, selectedIds, onAddTask]);

  if (isLoadingIndicators || isLoadingSettings) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography>Loading indicators...</Typography>
      </Box>
    );
  }

  if (indicatorsError || settingsError) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography color="error">
          Error loading data: {(indicatorsError as any)?.message || (settingsError as any)?.message}
        </Typography>
      </Box>
    );
  }

  if (!indicators || indicators.length === 0) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography color="text.secondary">No indicators available.</Typography>
      </Box>
    );
  }

  if (!region) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography color="text.secondary">
          Please configure a region in Settings to run indicators.
        </Typography>
      </Box>
    );
  }

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Local actions header: Compute selected indicators */}
      <Stack direction="row" alignItems="center" mb={1} mr={1}>
        <Box sx={{ flex: 1 }} />
        <Tooltip
          title={
            !region
              ? 'Please configure a region in Settings first'
              : selectedIds.length === 0
                ? 'Select at least one indicator'
                : 'Compute selected indicators'
          }
          placement="top"
        >
          <span>
            <IconButton
              onClick={handleRunSelected}
              disabled={!region || selectedIds.length === 0}
              size="large"
            >
              <PlayCircleOutlineIcon />
            </IconButton>
          </span>
        </Tooltip>
      </Stack>

      <IndicatorList
        indicators={indicators}
        selectedIds={selectedIds}
        onSelectionChange={handleSelectionChange}
        onSelectAll={handleSelectAll}
        onSelectNone={handleSelectNone}
        onSettings={handleSettings}
        onRun={handleRunIndicator}
        disabled={!region}
      />

      {/* Settings Dialog */}
      <SettingsDialog
        open={settingsDialogOpen}
        onClose={handleCloseSettings}
        indicator={settingsIndicator}
        onSave={handleSaveSettings}
      />
    </Box>
  );
}
