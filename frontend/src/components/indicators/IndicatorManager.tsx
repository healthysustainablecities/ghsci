import { useState, useEffect } from 'react';
import { Logger } from '../../utils/logger';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import SkeletonComponents from '../common/SkeletonComponents';
import LoadingComponents from '../common/LoadingComponents';
import {
  Box,
  Typography,
  Stack,
  Divider,
  ButtonGroup,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  Checkbox,
  FormControlLabel,
  IconButton,
  Tooltip,
  Button,
} from '@mui/material';
import SelectAllIcon from '@mui/icons-material/SelectAll';
import DeselectIcon from '@mui/icons-material/Deselect';
import { 
  PlayArrow as PlayArrowIcon, 
  Settings as SettingsIcon,
  Refresh as RefreshIcon
} from '@mui/icons-material';
import type { GeographicExtent } from '../../types/geographic';
import type { IndicatorSchema, LayerSource, LayerSourceType } from '../../generated/api';

import { useListIndicatorsApiV1IndicatorsGet, useRunIndicatorApiV1IndicatorsIndicatorIdRunPost, useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet } from '../../generated/api';
import IndicatorParameterDialog from './IndicatorParameterDialog';
import { hasConfigurableParameters } from '../../utils/parameterUtils';


const getLayersForIndicator = (geographicExtent: GeographicExtent | null): Record<string, LayerSource> => {
  // If we have a geographic extent with a place, use service-based loading
  if (geographicExtent?.place) {
    return {
      "population": {
        source_type: "service" as LayerSourceType,
        query: { place: geographicExtent.place },  // query should be a dict, not a string
      }
    };
  }
  
  // Fallback to hardcoded file when no place specified
  return {
    "population": {
      source_type: "file" as LayerSourceType,
      path: "/Users/rschifan/Desktop/projects/ghsci/data/population/population_2025.tif"
    }
  };
};

interface IndicatorListItemProps {
  indicator: IndicatorSchema;
  selected: boolean;
  onSelectionChange: (indicatorId: string, selected: boolean) => void;
  onOpenParameterDialog: (indicator: IndicatorSchema) => void;
  parameters?: Record<string, unknown>;
}

function IndicatorListItem({
  indicator,
  selected,
  onSelectionChange,
  onOpenParameterDialog,
  parameters,
}: IndicatorListItemProps) {
  const { data: schema } = useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet(indicator.id);
  
  const showSettingsIcon = schema && hasConfigurableParameters(schema);
  const hasCustomParameters = parameters && Object.keys(parameters).length > 0;
  
  return (
    <ListItem disablePadding>
      <ListItemButton
        onClick={() => onSelectionChange(indicator.id, !selected)}
        dense
        sx={{ py: 1 }}
      >
        <FormControlLabel
          control={
            <Checkbox
              checked={selected}
              onChange={(e) => {
                e.stopPropagation();
                onSelectionChange(indicator.id, e.target.checked);
              }}
              size="small"
            />
          }
          label=""
          sx={{ mr: 1, '& .MuiFormControlLabel-label': { display: 'none' } }}
        />
        <ListItemText
          primary={indicator.name}
          secondary={indicator.description}
          primaryTypographyProps={{
            variant: 'body2',
            fontWeight: 500,
          }}
          secondaryTypographyProps={{
            variant: 'caption',
            sx: {
              display: '-webkit-box',
              WebkitLineClamp: 2,
              WebkitBoxOrient: 'vertical',
              overflow: 'hidden',
            },
          }}
        />
        {showSettingsIcon && (
          <Tooltip title="Configure parameters">
            <IconButton
              size="small"
              onClick={(e) => {
                e.stopPropagation();
                onOpenParameterDialog(indicator);
              }}
              sx={{ 
                ml: 1,
                color: hasCustomParameters ? 'primary.main' : 'text.secondary'
              }}
            >
              <SettingsIcon fontSize="small" />
            </IconButton>
          </Tooltip>
        )}
      </ListItemButton>
    </ListItem>
  );
}

interface IndicatorManagerProps {
  geographicExtent: GeographicExtent | null;
  compact?: boolean;
  onIndicatorsRunStart?: () => void;
}

export default function IndicatorManager({
  geographicExtent,
  onIndicatorsRunStart,
}: IndicatorManagerProps) {
  const toasts = useCommonToasts();
  
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [parameters, setParameters] = useState<Record<string, Record<string, unknown>>>({});
  const [parameterDialogOpen, setParameterDialogOpen] = useState(false);
  const [selectedIndicator, setSelectedIndicator] = useState<IndicatorSchema | null>(null);
  const [initialSelectionMade, setInitialSelectionMade] = useState(false);

  // Use Orval hooks - simplified data access
  const indicatorsQuery = useListIndicatorsApiV1IndicatorsGet();
  const runIndicatorMutation = useRunIndicatorApiV1IndicatorsIndicatorIdRunPost();

  // Extract indicators - handle the response structure correctly
  // The hook might return AxiosResponse<IndicatorSchema[]> or IndicatorSchema[] directly
  // Let's handle both cases
  let indicators: IndicatorSchema[] = [];
  if (indicatorsQuery.data) {
    // Check if it's wrapped in AxiosResponse
    if ('data' in indicatorsQuery.data && Array.isArray(indicatorsQuery.data.data)) {
      indicators = indicatorsQuery.data.data;
    } else if (Array.isArray(indicatorsQuery.data)) {
      indicators = indicatorsQuery.data;
    }
  }
  const isLoading = indicatorsQuery.isLoading;
  const error = indicatorsQuery.error;

  // Comprehensive debugging to see exactly what we're getting
  useEffect(() => {
    console.log('=== IndicatorManager Debug ===');
    console.log('indicatorsQuery:', indicatorsQuery);
    console.log('indicatorsQuery.data:', indicatorsQuery.data);
    console.log('indicatorsQuery.data?.data:', indicatorsQuery.data?.data);
    console.log('indicatorsQuery.data?.data?.length:', indicatorsQuery.data?.data?.length);
    console.log('indicators (final):', indicators);
    console.log('indicators.length:', indicators.length);
    console.log('indicators type:', typeof indicators);
    console.log('Array.isArray(indicators):', Array.isArray(indicators));
    if (Array.isArray(indicators)) {
      console.log('First indicator:', indicators[0]);
      console.log('All indicator IDs:', indicators.map(i => i.id));
    }
    console.log('============================');
  }, [indicatorsQuery, indicators]);

  // Auto-select all indicators when they load (only once)
  useEffect(() => {
    if (Array.isArray(indicators) && indicators.length > 0 && !initialSelectionMade) {
      setSelectedIds(indicators.map(indicator => indicator.id));
      setInitialSelectionMade(true);
    }
  }, [indicators.length, initialSelectionMade]);

  const handleSelectionChange = (indicatorId: string, selected: boolean) => {
    setSelectedIds(prev =>
      selected
        ? [...prev, indicatorId]
        : prev.filter(id => id !== indicatorId)
    );
  };

  const handleSelectAll = () => {
    if (Array.isArray(indicators)) {
      setSelectedIds(indicators.map(i => i.id));
    }
  };

  const handleSelectNone = () => {
    setSelectedIds([]);
  };

  const handleOpenParameterDialog = (indicator: IndicatorSchema) => {
    setSelectedIndicator(indicator);
    setParameterDialogOpen(true);
  };

  const handleParametersChange = (indicatorId: string, newParameters: Record<string, unknown>) => {
    setParameters(prev => ({
      ...prev,
      [indicatorId]: newParameters,
    }));
  };

  const handleRunIndicators = async () => {
    if (selectedIds.length === 0) {
      toasts.showInfo('Please select at least one indicator to run.');
      return;
    }

    if (!geographicExtent) {
      toasts.showError('Please select a geographic region before running indicators.');
      return;
    }

    // Clear the job list before starting new indicators
    onIndicatorsRunStart?.();

    const selectedIndicatorNames = indicators
      .filter(indicator => selectedIds.includes(indicator.id))
      .map(indicator => indicator.name);

    toasts.showInfo(`Starting ${selectedIds.length} indicator${selectedIds.length > 1 ? 's' : ''}: ${selectedIndicatorNames.join(', ')}`);

    try {
      // Run indicators sequentially to avoid overwhelming the system
      let successCount = 0;
      const failedIndicators: string[] = [];

      for (const indicatorId of selectedIds) {
        try {
          const indicatorParams = parameters[indicatorId] || {};
          
          // TODO: This is a temporary hardcoded solution
          // In the future, this should come from UI configuration
          // const hardcodedLayers: Record<string, LayerSource> = {
          //   "population": {
          //     source_type: "file" as LayerSourceType,
          //     path: "/Users/rschifan/Desktop/projects/ghsci/data/population/population_2025.tif"
          //   }
          // };
          
          const hardcodedLayers = getLayersForIndicator(geographicExtent);

          await runIndicatorMutation.mutateAsync({
            indicatorId: indicatorId,
            data: {
              parameters: indicatorParams,
              layers: hardcodedLayers, // Using hardcoded layers for now
            }
          });
          successCount++;
        } catch (indicatorError) {
          const indicatorName = indicators.find(i => i.id === indicatorId)?.name || indicatorId;
          failedIndicators.push(indicatorName);
          Logger.error(`Failed to run indicator: ${indicatorName}`, indicatorError);
        }
      }

      // Provide comprehensive feedback
      if (successCount === selectedIds.length) {
        toasts.showSuccess(`Successfully started all ${successCount} indicator${successCount > 1 ? 's' : ''}! Check the Jobs page to monitor progress.`);
      } else if (successCount > 0) {
        toasts.showSuccess(`Started ${successCount} of ${selectedIds.length} indicators successfully.`);
        if (failedIndicators.length > 0) {
          toasts.showError(`Failed to start: ${failedIndicators.join(', ')}`);
        }
      } else {
        toasts.showError('Failed to start any indicators. Please check your parameters and try again.');
      }

    } catch (err) {
      Logger.error('Failed to run indicators:', err);
      toasts.showError('Failed to run indicators. Please check the console for details.');
    }
  };

  // Handle loading state with skeleton
  if (isLoading) {
    return (
      <Box sx={{ p: 2 }}>
        <Typography variant="h6" gutterBottom>
          Indicators
        </Typography>
        <SkeletonComponents.IndicatorList count={6} />
      </Box>
    );
  }

  // Handle error state
  if (error) {
    Logger.error('Failed to load indicators:', error);
    return (
      <Box sx={{ p: 2 }}>
        <Typography variant="h6" gutterBottom>
          Indicators
        </Typography>
        <Box sx={{ textAlign: 'center', py: 4 }}>
          <Typography variant="body1" color="error" sx={{ mb: 2 }}>
            Failed to load indicators
          </Typography>
          <Button
            variant="outlined"
            onClick={() => indicatorsQuery.refetch()}
            startIcon={<RefreshIcon />}
          >
            Retry
          </Button>
        </Box>
      </Box>
    );
  }

  return (
    <Box>
      {/* Header with selection controls */}
      <Stack direction="row" justifyContent="space-between" alignItems="center" sx={{ p: 2, pb: 1 }}>
        <Typography variant="h6" fontWeight="600">
          Indicators ({indicators.length})
        </Typography>
        <Stack direction="row" spacing={1} alignItems="center">
          <Typography variant="body2" color="text.secondary">
            {selectedIds.length} selected
          </Typography>
          <ButtonGroup size="small" variant="outlined">
            <IconButton
              size="small"
              onClick={handleSelectAll}
            >
              <SelectAllIcon />
            </IconButton>
            <IconButton
              size="small"
              onClick={handleSelectNone}
            >
              <DeselectIcon />
            </IconButton>
          </ButtonGroup>
        </Stack>
      </Stack>

      <Divider />

      {/* Indicator List */}
      <List disablePadding sx={{ maxHeight: 400, overflow: 'auto' }}>
        {Array.isArray(indicators) && indicators.map((indicator) => (
          <IndicatorListItem
            key={indicator.id}
            indicator={indicator}
            selected={selectedIds.includes(indicator.id)}
            onSelectionChange={handleSelectionChange}
            onOpenParameterDialog={handleOpenParameterDialog}
            parameters={parameters[indicator.id]}
          />
        ))}
      </List>

      <Divider />

      {/* Run Button */}
      <Box sx={{ p: 2 }}>
        {!geographicExtent && (
          <Typography 
            variant="body2" 
            color="warning.main" 
            sx={{ mb: 1, textAlign: 'center', fontStyle: 'italic' }}
          >
            ⚠️ Please select a geographic region to run the indicators pipeline
          </Typography>
        )}
        <Tooltip 
          title={
            !geographicExtent 
              ? "Please select a geographic region first"
              : selectedIds.length === 0 
                ? "Please select at least one indicator"
                : `Run ${selectedIds.length} selected indicator${selectedIds.length > 1 ? 's' : ''}`
          }
          placement="top"
        >
          <span>
            <LoadingComponents.Button
              variant="contained"
              fullWidth
              startIcon={<PlayArrowIcon />}
              onClick={handleRunIndicators}
              disabled={selectedIds.length === 0 || !geographicExtent}
              loading={runIndicatorMutation.isPending}
              loadingText="Running..."
              size="medium"
            >
              Run
            </LoadingComponents.Button>
          </span>
        </Tooltip>
      </Box>

      {/* Parameter Configuration Dialog */}
      <IndicatorParameterDialog
        open={parameterDialogOpen}
        onClose={() => setParameterDialogOpen(false)}
        indicator={selectedIndicator}
        initialValues={selectedIndicator ? (parameters[selectedIndicator.id] || {}) : {}}
        onParametersChange={(params) => {
          if (selectedIndicator) {
            handleParametersChange(selectedIndicator.id, params);
          }
        }}
      />
    </Box>
  );
}