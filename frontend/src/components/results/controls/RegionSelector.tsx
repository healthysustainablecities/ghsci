/**
 * Region selection component for filtering results by geographic region
 */
import { FormControl, InputLabel, MenuItem, Select } from '@mui/material';
import { useEffect, useMemo } from 'react';
import type { ResultItem } from '../../../generated/api';

export interface RegionSelectorProps {
  /** Available result layers to extract regions from */
  results: ResultItem[];
  /** Currently selected region */
  selectedRegion: string | null;
  /** Callback when region selection changes */
  onRegionChange: (region: string | null) => void;
  /** Whether the selector is disabled */
  disabled?: boolean;
  /** Label for the select field */
  label?: string;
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
    return pathParts[outputIndex + 1];
  }

  return 'Unknown';
}

/**
 * RegionSelector component for choosing which geographic region to display
 */
export function RegionSelector({
  results,
  selectedRegion,
  onRegionChange,
  disabled = false,
  label = 'Select Region',
  size = 'small',
  fullWidth = true,
}: RegionSelectorProps) {
  // Extract unique regions from results - memoized to prevent unnecessary re-renders
  const availableRegions = useMemo(() => {
    return Array.from(
      new Set(results.map(result => getRegionFromResult(result)))
    )
      .filter(region => region !== 'Unknown')
      .sort();
  }, [results]);

  // Debug logging only when values actually change
  useEffect(() => {
    console.log('RegionSelector - Available regions:', availableRegions);
  }, [availableRegions]);

  useEffect(() => {
    console.log('RegionSelector - selectedRegion prop:', selectedRegion);
  }, [selectedRegion]);

  return (
    <FormControl size={size} fullWidth={fullWidth} disabled={disabled}>
      <InputLabel id="region-select-label">{label}</InputLabel>
      <Select
        labelId="region-select-label"
        id="region-select"
        value={selectedRegion ?? ''}
        label={label}
        onChange={e => {
          const region = String(e.target.value);
          console.log('RegionSelector - onChange called with:', region);
          onRegionChange(region || null); // Convert empty string to null
        }}
      >
        {/* Available regions */}
        {availableRegions.map(region => (
          <MenuItem key={region} value={region}>
            {region.charAt(0).toUpperCase() + region.slice(1)}
          </MenuItem>
        ))}

        {/* Show message if no regions */}
        {availableRegions.length === 0 && (
          <MenuItem disabled>
            <em>No regions available</em>
          </MenuItem>
        )}
      </Select>
    </FormControl>
  );
}

export default RegionSelector;
