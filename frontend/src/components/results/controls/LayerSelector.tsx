/**
 * Two-phase layer selection component: Region → Indicator
 * Provides a cleaner, more intuitive way to select results
 */
import { Box, Stack } from '@mui/material';
import { useCallback, useEffect, useMemo, useState } from 'react';
import type { ResultItem } from '../../../generated/api';
import {
  getIndicatorIdFromPath,
  type SelectedLayer,
} from '../hooks/useResultsData';
import { IndicatorSelector } from './IndicatorSelector';
import { RegionSelector } from './RegionSelector';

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
 * Extract region from result path or metadata
 */
function getRegionFromResult(result: ResultItem): string {
  // Try metadata first
  const metadata = result.metadata as Record<string, unknown>;
  if (metadata?.region && typeof metadata.region === 'string') {
    return metadata.region;
  }

  // Fallback to path analysis (e.g., "output/turin/indicators/...")
  const pathParts = result.path.replace(/\\/g, '/').split('/');
  const outputIndex = pathParts.findIndex(part => part === 'output');
  if (outputIndex !== -1 && pathParts[outputIndex + 1]) {
    const region = pathParts[outputIndex + 1];
    console.log('Extracted region:', region, 'from path:', result.path);
    return region;
  }

  console.warn('Could not extract region from path:', result.path);
  return 'Unknown';
}

/**
 * Two-phase LayerSelector: Region selector automatically updates available indicators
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
  // Local state for region and indicator selection
  const [selectedRegion, setSelectedRegion] = useState<string | null>(null);
  const [selectedIndicatorId, setSelectedIndicatorId] = useState<string | null>(
    null
  );

  // Auto-select first region and first indicator when data is loaded
  useEffect(() => {
    // Only auto-select if nothing is currently selected and we have results
    if (!selectedRegion && !selectedIndicatorId && results.length > 0) {
      console.log('LayerSelector - Auto-selecting first available options');

      // Get available regions
      const availableRegions = Array.from(
        new Set(results.map(result => getRegionFromResult(result)))
      )
        .filter(region => region !== 'Unknown')
        .sort();

      if (availableRegions.length > 0) {
        const firstRegion = availableRegions[0];
        console.log(
          'LayerSelector - Auto-selecting first region:',
          firstRegion
        );
        setSelectedRegion(firstRegion);

        // Get available indicators for the first region
        const regionResults = results.filter(
          result => getRegionFromResult(result) === firstRegion
        );
        const availableIndicators = Array.from(
          new Set(
            regionResults
              .map(result => getIndicatorIdFromPath(result.path))
              .filter((id): id is string => id !== null)
          )
        ).sort();

        if (availableIndicators.length > 0) {
          const firstIndicator = availableIndicators[0];
          console.log(
            'LayerSelector - Auto-selecting first indicator:',
            firstIndicator
          );
          setSelectedIndicatorId(firstIndicator);

          // Find the matching result and trigger layer change
          const matchingResult = results.find(result => {
            const resultRegion = getRegionFromResult(result);
            const resultIndicatorId = getIndicatorIdFromPath(result.path);
            return (
              resultRegion === firstRegion &&
              resultIndicatorId === firstIndicator
            );
          });

          if (matchingResult) {
            console.log(
              'LayerSelector - Auto-selecting layer:',
              matchingResult
            );
            onLayerChange({
              jobId: matchingResult.job_id,
              result: matchingResult,
            });
          }
        }
      }
    }
  }, [results, selectedRegion, selectedIndicatorId, onLayerChange]);

  // Filter results by selected region
  const filteredResults = useMemo(() => {
    console.log('LayerSelector - selectedRegion:', selectedRegion);
    if (!selectedRegion) {
      console.log('LayerSelector - No region selected, returning empty array');
      return []; // Return empty array when no region selected
    }
    const filtered = results.filter(
      result => getRegionFromResult(result) === selectedRegion
    );
    console.log(
      'LayerSelector - Filtered results for region:',
      selectedRegion,
      filtered
    );
    return filtered;
  }, [results, selectedRegion]);

  // Handle region selection
  const handleRegionChange = useCallback(
    (region: string | null) => {
      console.log('LayerSelector - handleRegionChange called with:', region);
      setSelectedRegion(region);
      setSelectedIndicatorId(null); // Reset indicator when region changes
      onLayerChange(null); // Clear layer selection

      // Auto-select the first indicator for the new region
      if (region) {
        const regionResults = results.filter(
          result => getRegionFromResult(result) === region
        );
        const availableIndicators = Array.from(
          new Set(
            regionResults
              .map(result => getIndicatorIdFromPath(result.path))
              .filter((id): id is string => id !== null)
          )
        ).sort();

        if (availableIndicators.length > 0) {
          const firstIndicator = availableIndicators[0];
          console.log(
            'LayerSelector - Auto-selecting first indicator for region:',
            region,
            firstIndicator
          );
          setSelectedIndicatorId(firstIndicator);

          // Find the matching result and trigger layer change
          const matchingResult = results.find(result => {
            const resultRegion = getRegionFromResult(result);
            const resultIndicatorId = getIndicatorIdFromPath(result.path);
            return (
              resultRegion === region && resultIndicatorId === firstIndicator
            );
          });

          if (matchingResult) {
            console.log(
              'LayerSelector - Auto-selecting layer for region change:',
              matchingResult
            );
            onLayerChange({
              jobId: matchingResult.job_id,
              result: matchingResult,
            });
          }
        }
      }
    },
    [results, onLayerChange]
  );

  // Handle indicator selection
  const handleIndicatorChange = useCallback(
    (indicatorId: string | null) => {
      setSelectedIndicatorId(indicatorId);

      if (!indicatorId || !selectedRegion) {
        onLayerChange(null);
        return;
      }

      // Find the matching result for the current region + selected indicator
      const matchingResult = results.find(result => {
        const resultRegion = getRegionFromResult(result);
        const resultIndicatorId = getIndicatorIdFromPath(result.path);
        return (
          resultRegion === selectedRegion && resultIndicatorId === indicatorId
        );
      });

      if (matchingResult) {
        // Create SelectedLayer with the matching result
        onLayerChange({
          jobId: matchingResult.job_id,
          result: matchingResult,
        });
      } else {
        console.warn('No matching result found for:', {
          selectedRegion,
          indicatorId,
        });
        onLayerChange(null);
      }
    },
    [results, selectedRegion, onLayerChange]
  );

  // Sync local state with external selectedLayer changes
  // Only sync when selectedLayer is provided from outside, don't reset when null
  useMemo(() => {
    if (selectedLayer) {
      const region = getRegionFromResult(selectedLayer.result);
      const indicatorId = getIndicatorIdFromPath(selectedLayer.result.path);

      console.log('LayerSelector - Syncing with external selectedLayer:', {
        region,
        indicatorId,
      });

      if (region !== selectedRegion) setSelectedRegion(region);
      if (indicatorId !== selectedIndicatorId)
        setSelectedIndicatorId(indicatorId);
    }
    // Remove the else clause that was resetting state to null
  }, [selectedLayer, selectedRegion, selectedIndicatorId]);

  return (
    <Box>
      <Stack spacing={2}>
        {/* Region Selector */}
        <RegionSelector
          results={results}
          selectedRegion={selectedRegion}
          onRegionChange={handleRegionChange}
          disabled={disabled}
          size={size}
          fullWidth={fullWidth}
        />

        {/* Indicator Selector - only enabled when region is selected */}
        <IndicatorSelector
          results={filteredResults}
          selectedIndicatorId={selectedIndicatorId}
          onIndicatorChange={handleIndicatorChange}
          indicatorNameById={indicatorNameById}
          disabled={disabled || !selectedRegion}
          size={size}
          fullWidth={fullWidth}
        />
      </Stack>
    </Box>
  );
}

export default LayerSelector;
