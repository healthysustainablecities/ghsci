import { PlayCircleOutline as PlayCircleOutlineIcon } from '@mui/icons-material';
import { Box, IconButton, Stack, Tooltip } from '@mui/material';

import IndicatorList from './IndicatorList';
import SettingsDialog from './SettingsDialog';
import type { IndicatorManagerViewProps } from './types';

export function IndicatorManagerView({
  indicators,
  selectedIds,
  region,
  onSelectionChange,
  onSelectAll,
  onSelectNone,
  onSettings,
  onRun,
  onRunSelected,
  settingsDialogOpen,
  settingsIndicator,
  onCloseSettings,
  onSaveSettings,
}: IndicatorManagerViewProps) {
  return (
    <Box sx={{ height: '100%', display: 'flex', flexDirection: 'column' }}>
      {/* Local actions header: Compute selected indicators */}
      <Stack direction="row" alignItems="center" mb={1} mr={1}>
        <Box sx={{ flex: 1 }} />
        <Tooltip
          title={
            !region
              ? 'Please configure a region in Settings first'
              : selectedIds.length === 0
                ? 'Select at least one indicator'
                : 'Compute selected indicators'
          }
          placement="top"
        >
          <span>
            <IconButton
              onClick={onRunSelected}
              disabled={!region || selectedIds.length === 0}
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
        onSelectionChange={onSelectionChange}
        onSelectAll={onSelectAll}
        onSelectNone={onSelectNone}
        onSettings={onSettings}
        onRun={onRun}
        disabled={!region}
      />

      {/* Settings Dialog */}
      <SettingsDialog
        open={settingsDialogOpen}
        onClose={onCloseSettings}
        indicator={settingsIndicator}
        onSave={onSaveSettings}
      />
    </Box>
  );
}
