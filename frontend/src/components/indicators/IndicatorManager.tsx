import { Box, Typography } from '@mui/material';
import { useCallback, useEffect, useState } from 'react';

import type { IndicatorSchema } from '../../generated/api';
import { useIndicatorData } from './hooks/useIndicatorData';
import { useIndicatorSelection } from './hooks/useIndicatorSelection';
import { IndicatorManagerView } from './IndicatorManagerView';
import type { IndicatorManagerProps } from './types';

export default function IndicatorManager({
  onAddTask,
}: IndicatorManagerProps) {
  // Use custom hooks
  const { indicators, region, placeName, isLoading, error } = useIndicatorData();
  const { selectedIds, toggleSelection, selectAll, selectNone } = useIndicatorSelection();

  // Settings dialog state
  const [settingsDialogOpen, setSettingsDialogOpen] = useState(false);
  const [settingsIndicator, setSettingsIndicator] = useState<IndicatorSchema | null>(null);

  // Auto-select all indicators when they first load (only once)
  useEffect(() => {
    if (indicators && indicators.length > 0 && selectedIds.length === 0) {
      selectAll(indicators);
    }
  }, [indicators, selectedIds.length, selectAll]);

  // Event handlers
  const handleSelectAll = useCallback(() => {
    selectAll(indicators);
  }, [indicators, selectAll]);

  const handleRunSelected = useCallback(() => {
    if (!region || selectedIds.length === 0) return;
    selectedIds.forEach(indicatorId => {
      onAddTask?.(indicatorId, placeName);
    });
  }, [region, placeName, selectedIds, onAddTask]);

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
      console.warn('Saving parameters:', parameters);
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

  // Early returns for loading/error states
  if (isLoading) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography>Loading indicators...</Typography>
      </Box>
    );
  }

  if (error) {
    return (
      <Box sx={{ p: 2, textAlign: 'center' }}>
        <Typography color="error">
          Error loading data: {(error as Error)?.message || 'Unknown error'}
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

  // Render presentational component
  return (
    <IndicatorManagerView
      indicators={indicators}
      selectedIds={selectedIds}
      region={region}
      onSelectionChange={toggleSelection}
      onSelectAll={handleSelectAll}
      onSelectNone={selectNone}
      onSettings={handleSettings}
      onRun={handleRunIndicator}
      onRunSelected={handleRunSelected}
      settingsDialogOpen={settingsDialogOpen}
      settingsIndicator={settingsIndicator}
      onCloseSettings={handleCloseSettings}
      onSaveSettings={handleSaveSettings}
    />
  );
}
