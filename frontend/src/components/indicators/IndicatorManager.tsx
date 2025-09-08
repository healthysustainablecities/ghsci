import { PlayCircleOutline as PlayCircleOutlineIcon } from '@mui/icons-material';
import { Box, IconButton, Stack, Tooltip, Typography } from '@mui/material';
import React, { useCallback, useState } from 'react';

import type { IndicatorSchema } from '../../generated/api';
import { useListIndicatorsApiV1IndicatorsGet } from '../../generated/api';
import type { GeographicExtent } from '../../types/geographic';
import IndicatorList from './IndicatorList';
import SettingsDialog from './SettingsDialog';

interface IndicatorManagerProps {
  geographicExtent: GeographicExtent | null;
  onAddTask?: ((indicatorId: string, place: string) => void) | null;
}

export default function IndicatorManager({
  geographicExtent,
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

  // Extract indicators from AxiosResponse
  const indicators = indicatorsResponse?.data || [];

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
      if (!geographicExtent) return;

      // Get the place from geographicExtent
      const place = geographicExtent.place || 'Alessandria';

      // Just call the callback - let the parent handle the API call
      if (onAddTask) {
        onAddTask(indicator.id, place);
      }
    },
    [geographicExtent, onAddTask]
  );

  const handleRunSelected = useCallback(async () => {
    if (!geographicExtent || selectedIds.length === 0) return;

    // Get the place from geographicExtent
    const place = geographicExtent.place || 'Alessandria';

    // Just call the callback for all selected indicators - let the parent handle the API calls
    if (onAddTask) {
      selectedIds.forEach(indicatorId => {
        onAddTask(indicatorId, place);
      });
    }
  }, [geographicExtent, selectedIds, onAddTask]);

  if (isLoadingIndicators) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography>Loading indicators...</Typography>
      </Box>
    );
  }

  if (indicatorsError) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography color="error">
          Error loading indicators: {indicatorsError.message}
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

  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Local actions header: Compute selected indicators */}
      <Stack direction="row" alignItems="center" mb={1} mr={1}>
        <Box sx={{ flex: 1 }} />
        <Tooltip
          title={
            !geographicExtent
              ? 'Please select a geographic region first'
              : selectedIds.length === 0
                ? 'Select at least one indicator'
                : 'Compute selected indicators'
          }
          placement="top"
        >
          <span>
            <IconButton
              onClick={handleRunSelected}
              disabled={!geographicExtent || selectedIds.length === 0}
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
        disabled={!geographicExtent}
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
