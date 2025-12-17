/**
 * Layer selection component for indicators
 * Results are pre-filtered by region from the parent component
 */
import { Box, Stack } from '@mui/material';
import { useCallback, useEffect, useState } from 'react';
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
    // Only auto-select if:
    // 1. We have valid results
    // 2. No layer is currently selected (to avoid overwriting user selection)
    // 3. We have indicator names available
    if (
      !results ||
      results.length === 0 ||
      selectedLayer ||
      !indicatorNameById?.size
    ) {
      // Auto-selection skipped - this is normal behavior
      return;
    }

    // Filter out invalid results
    const validResults = results.filter(
      result => result.job_id && result.path && result.path.trim() !== ''
    );

    if (validResults.length === 0) {
      console.warn('No valid results found for auto-selection');
      return;
    }

    // Get available indicators and select the first one
    const availableIndicators = Array.from(
      new Set(
        validResults
          .map(result => getIndicatorIdFromPath(result.path))
          .filter((id): id is string => id !== null)
      )
    ).sort();

    if (availableIndicators.length > 0) {
      const firstIndicator = availableIndicators[0];
      // Auto-selecting first available indicator

      setSelectedIndicatorId(firstIndicator);

      // Find matching result and trigger layer change
      const matchingResult = validResults.find(result => {
        const resultIndicatorId = getIndicatorIdFromPath(result.path);
        return resultIndicatorId === firstIndicator;
      });

      if (matchingResult) {
        // Found matching result for auto-selection
        onLayerChange({
          jobId: matchingResult.job_id,
          result: matchingResult,
        });
      } else {
        console.warn('No matching result found for auto-selected indicator:', firstIndicator);
      }
    } else {
      console.warn('No available indicators found for auto-selection');
    }
  }, [results, selectedLayer, indicatorNameById, onLayerChange]);

  // Handle indicator selection
  const handleIndicatorChange = useCallback(
    (indicatorId: string | null) => {
      setSelectedIndicatorId(indicatorId);

      if (!indicatorId) {
        onLayerChange(null);
        return;
      }

      // Filter valid results first
      const validResults = results.filter(
        result => result.job_id && result.path && result.path.trim() !== ''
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
  useEffect(() => {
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
