/**
 * Indicator selection component for choosing which indicator to display
 */
import { FormControl, InputLabel, MenuItem, Select } from '@mui/material';
import { useEffect, useMemo } from 'react';
import type { ResultItem } from '../../../generated/api';
import { getIndicatorIdFromPath } from '../hooks/useResultsData';

export interface IndicatorSelectorProps {
  /** Available result layers filtered by region */
  results: ResultItem[];
  /** Currently selected indicator ID */
  selectedIndicatorId: string | null;
  /** Callback when indicator selection changes */
  onIndicatorChange: (indicatorId: string | null) => void;
  /** Map of indicator ID to human-readable name */
  indicatorNameById: Map<string, string>;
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
 * IndicatorSelector component for choosing which indicator to display
 */
export function IndicatorSelector({
  results,
  selectedIndicatorId,
  onIndicatorChange,
  indicatorNameById,
  disabled = false,
  label = 'Indicator',
  size = 'small',
  fullWidth = true,
}: IndicatorSelectorProps) {
  // Extract unique indicators from results - memoized to prevent unnecessary re-renders
  const availableIndicators = useMemo(() => {
    return Array.from(
      new Set(
        results
          .map(result => getIndicatorIdFromPath(result.path))
          .filter((id): id is string => id !== null)
      )
    ).sort();
  }, [results]);

  // Debug logging only when values actually change
  useEffect(() => {
    console.log(
      'IndicatorSelector - Available indicators:',
      availableIndicators,
      'from results:',
      results,
      'disabled:',
      disabled
    );
  }, [availableIndicators, results, disabled]);

  // Auto-select the first available indicator when none is selected
  useEffect(() => {
    if (!selectedIndicatorId && availableIndicators.length > 0) {
      onIndicatorChange(availableIndicators[0] || null);
    }
  }, [selectedIndicatorId, availableIndicators, onIndicatorChange]);

  return (
    <FormControl size={size} fullWidth={fullWidth} disabled={disabled}>
      <InputLabel id="indicator-select-label">{label}</InputLabel>
      <Select
        labelId="indicator-select-label"
        id="indicator-select"
        value={selectedIndicatorId ?? ''}
        label={label}
        onChange={e => {
          const indicatorId = String(e.target.value);
          onIndicatorChange(indicatorId || null);
        }}
      >
        {/* Available indicators */}
        {availableIndicators.map(indicatorId => {
          const displayName = indicatorNameById.get(indicatorId) || indicatorId;
          return (
            <MenuItem key={indicatorId} value={indicatorId}>
              {displayName}
            </MenuItem>
          );
        })}

        {/* Show message if no indicators */}
        {availableIndicators.length === 0 && (
          <MenuItem disabled>
            <em>No indicators available</em>
          </MenuItem>
        )}
      </Select>
    </FormControl>
  );
}

export default IndicatorSelector;
