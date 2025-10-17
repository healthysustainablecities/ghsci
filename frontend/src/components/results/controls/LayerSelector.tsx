/**
 * Layer selection component for indicators
 * Results are pre-filtered by region from the parent component
 */
import { Box, Stack } from '@mui/material';
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { ResultItem } from '../../../generated/api';
import {
    getIndicatorIdFromPath,
    type SelectedLayer,
} from '../hooks/useResultsData';
import { IndicatorSelector } from './IndicatorSelector';

export interface LayerSelectorProps {
  /** Available result layers */
  results: ResultItem[];
  /** Currently selected layer */
  selectedLayer: SelectedLayer | null;
  /** Callback when layer selection changes */
  onLayerChange: (layer: SelectedLayer | null) => void;
  /** Map of indicator ID to human-readable name */
  indicatorNameById: Map<string, string>;
  /** Whether the selector is disabled */
  disabled?: boolean;
  /** Size variant */
  size?: 'small' | 'medium';
  /** Full width styling */
  fullWidth?: boolean;
}


/**
 * LayerSelector: Shows indicator selector for pre-filtered results
 */
export function LayerSelector({
  results,
  selectedLayer,
  onLayerChange,
  indicatorNameById,
  disabled = false,
  size = 'small',
  fullWidth = true,
}: LayerSelectorProps) {
  // Local state for indicator selection
  const [selectedIndicatorId, setSelectedIndicatorId] = useState<string | null>(
    null
  );

  // Auto-select first indicator when data is loaded
  useEffect(() => {
    // Only auto-select if nothing is currently selected and we have results
    if (!selectedIndicatorId && results.length > 0) {
      // Filter out any results that might be stale (no job_id or invalid paths)
      const validResults = results.filter(result =>
        result.job_id &&
        result.path &&
        result.path.trim() !== ''
      );

      if (validResults.length === 0) {
        console.warn('No valid results found for auto-selection');
        return;
      }

      const availableIndicators = Array.from(
        new Set(
          validResults
            .map(result => getIndicatorIdFromPath(result.path))
            .filter((id): id is string => id !== null)
        )
      ).sort();

      if (availableIndicators.length > 0) {
        const firstIndicator = availableIndicators[0];
        setSelectedIndicatorId(firstIndicator);

        // Find the matching result and trigger layer change
        const matchingResult = validResults.find(result => {
          const resultIndicatorId = getIndicatorIdFromPath(result.path);
          return resultIndicatorId === firstIndicator;
        });

        if (matchingResult) {
          onLayerChange({
            jobId: matchingResult.job_id,
            result: matchingResult,
          });
        }
      }
    }
  }, [results, selectedIndicatorId, onLayerChange]);

  // Handle indicator selection
  const handleIndicatorChange = useCallback(
    (indicatorId: string | null) => {
      setSelectedIndicatorId(indicatorId);

      if (!indicatorId) {
        onLayerChange(null);
        return;
      }

      // Filter valid results first
      const validResults = results.filter(result =>
        result.job_id &&
        result.path &&
        result.path.trim() !== ''
      );

      // Find the matching result for the selected indicator
      const matchingResult = validResults.find(result => {
        const resultIndicatorId = getIndicatorIdFromPath(result.path);
        return resultIndicatorId === indicatorId;
      });

      if (matchingResult) {
        // Create SelectedLayer with the matching result
        onLayerChange({
          jobId: matchingResult.job_id,
          result: matchingResult,
        });
      } else {
        onLayerChange(null);
      }
    },
    [results, onLayerChange]
  );

  // Sync local state with external selectedLayer changes
  useMemo(() => {
    if (selectedLayer) {
      const indicatorId = getIndicatorIdFromPath(selectedLayer.result.path);
      if (indicatorId !== selectedIndicatorId) {
        setSelectedIndicatorId(indicatorId);
      }
    }
  }, [selectedLayer, selectedIndicatorId]);

  return (
    <Box>
      <Stack spacing={2}>
        {/* Indicator Selector */}
        <IndicatorSelector
          results={results}
          selectedIndicatorId={selectedIndicatorId}
          onIndicatorChange={handleIndicatorChange}
          indicatorNameById={indicatorNameById}
          disabled={disabled}
          size={size}
          fullWidth={fullWidth}
        />
      </Stack>
    </Box>
  );
}

export default LayerSelector;
