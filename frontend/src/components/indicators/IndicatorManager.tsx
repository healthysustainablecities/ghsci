import React, { useState, useCallback } from 'react';
import {
  Box,
  Typography,
  Stack,
  IconButton,
  Tooltip,
  Alert,
} from '@mui/material';
import {
  PlayCircleOutline as PlayCircleOutlineIcon,
} from '@mui/icons-material';

import type { IndicatorSchema } from '../../generated/api';
import type { GeographicExtent } from '../../types/geographic';
import { useListIndicatorsApiV1IndicatorsGet } from '../../generated/api';
import IndicatorList from './IndicatorList';
import SettingsDialog from './SettingsDialog';



interface IndicatorManagerProps {
  geographicExtent: GeographicExtent | null;
  onAddTask?: ((indicatorId: string, place: string) => void) | null;
}

export default function IndicatorManager({ geographicExtent, onAddTask }: IndicatorManagerProps) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [settingsDialogOpen, setSettingsDialogOpen] = useState(false);
  const [settingsIndicator, setSettingsIndicator] = useState<IndicatorSchema | null>(null);
  
  const {
    data: indicatorsResponse,
    isLoading: isLoadingIndicators,
    error: indicatorsError,
  } = useListIndicatorsApiV1IndicatorsGet();
  
  // Extract indicators from AxiosResponse
  const indicators = indicatorsResponse?.data || [];
  
  // Set all indicators selected by default when they load
  React.useEffect(() => {
    if (indicators.length > 0 && selectedIds.length === 0) {
      setSelectedIds(indicators.map(ind => ind.id));
    }
  }, [indicators]); // Only depend on indicators, not selectedIds.length
  

  
  const handleSelectionChange = useCallback((indicatorId: string, selected: boolean) => {
    setSelectedIds(prev => 
      selected 
        ? [...prev, indicatorId]
        : prev.filter(id => id !== indicatorId)
    );
  }, []);
  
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
  
  const handleSaveSettings = useCallback((parameters: Record<string, unknown>) => {
    // TODO: Implement parameter saving
    console.log('Saving parameters:', parameters);
    handleCloseSettings();
  }, [handleCloseSettings]);
  
  const handleRunIndicator = useCallback(async (indicator: IndicatorSchema) => {
    if (!geographicExtent) return;

    // Get the place from geographicExtent
    const place = geographicExtent.place || 'Alessandria';

    // Just call the callback - let the parent handle the API call
    if (onAddTask) {
      onAddTask(indicator.id, place);
    }
  }, [geographicExtent, onAddTask]);
  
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
        <Typography color="text.secondary">
          No indicators available.
        </Typography>
      </Box>
    );
  }
  
  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Header */}
      <Box sx={{ p: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Stack direction="row" justifyContent="space-between" alignItems="center">
          <Typography variant="h5" component="h1" fontWeight="600">
            Indicators
          </Typography>
          <Tooltip 
            title={
              !geographicExtent 
                ? "Please select a geographic region first"
                : selectedIds.length > 0 
                  ? `Run ${selectedIds.length} selected indicator${selectedIds.length > 1 ? 's' : ''}`
                  : "No indicators selected"
            }
            placement="top"
          >
            <span>
              <Typography variant="body2" component="span" sx={{ mr: 1 }}>Compute all indicators</Typography>
              <IconButton
                size="medium"
                onClick={handleRunSelected}
                disabled={!geographicExtent || selectedIds.length === 0}
              >
              <PlayCircleOutlineIcon />
              </IconButton>
            </span>
          </Tooltip>
        </Stack>
        
        {!geographicExtent && (
          <Alert severity="warning" sx={{ mt: 2 }}>
            Please select a geographic region to run the indicators pipeline
          </Alert>
        )}
      </Box>

      {/* Main Content - Just the Indicator List */}
      <Box sx={{ flexGrow: 1, overflow: 'hidden' }}>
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
      </Box>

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