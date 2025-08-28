import {
  Grid,
  Typography,
  Stack,
  Box,
  IconButton,
  Tooltip,
} from '@mui/material';
import {
  SelectAll as SelectAllIcon,
  Deselect as DeselectIcon,
} from '@mui/icons-material';

import type { IndicatorSchema } from '../../generated/api';
import IndicatorCard from './IndicatorCard';

interface IndicatorListProps {
  indicators: IndicatorSchema[];
  selectedIds: string[];
  onSelectionChange: (indicatorId: string, selected: boolean) => void;
  onSelectAll: () => void;
  onSelectNone: () => void;
  onSettings: (indicator: IndicatorSchema) => void;
  onRun: (indicator: IndicatorSchema) => void;
  disabled?: boolean;
}

export default function IndicatorList({
  indicators,
  selectedIds,
  onSelectionChange,
  onSelectAll,
  onSelectNone,
  onSettings,
  onRun,
  disabled = false,
}: IndicatorListProps) {
  return (
    <Box>
      {/* Header with selection controls */}
      <Stack direction="row" justifyContent="right" alignItems="center" sx={{ p: 2, pb: 1 }}>
        <Stack direction="row" spacing={1} alignItems="center">
          <Typography variant="body2" color="text.secondary">
            {selectedIds.length} selected
          </Typography>
          <Stack direction="row" spacing={1}>
            <Tooltip title="Select all indicators">
              <IconButton
                size="small"
                onClick={onSelectAll}
              >
                <SelectAllIcon fontSize="small" />
              </IconButton>
            </Tooltip>
            <Tooltip title="Deselect all indicators">
              <IconButton
                size="small"
                onClick={onSelectNone}
              >
                <DeselectIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          </Stack>
        </Stack>
      </Stack>

      {/* Indicator Grid */}
      <Grid container spacing={2} sx={{ p: 2, pt: 0 }}>
        {indicators.map((indicator) => (
          <Grid size={{ xs: 12, sm: 12, md: 6, lg: 6 }} key={indicator.id}>
            <IndicatorCard
              indicator={indicator}
              selected={selectedIds.includes(indicator.id)}
              onSelectionChange={onSelectionChange}
              onSettings={onSettings}
              onRun={onRun}
              disabled={disabled}
            />
          </Grid>
        ))}
      </Grid>
    </Box>
  );
}
