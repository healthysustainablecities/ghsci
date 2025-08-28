import {
  Card,
  CardContent,
  Typography,
  IconButton,
  Stack,
  Chip,
  Box,
  Checkbox,
} from '@mui/material';
import {
  Settings as SettingsIcon,
  PlayArrow as PlayArrowIcon,
} from '@mui/icons-material';

import type { IndicatorSchema } from '../../generated/api';

interface IndicatorCardProps {
  indicator: IndicatorSchema;
  selected: boolean;
  onSelectionChange: (indicatorId: string, selected: boolean) => void;
  onSettings: (indicator: IndicatorSchema) => void;
  onRun: (indicator: IndicatorSchema) => void;
  disabled?: boolean;
}

export default function IndicatorCard({
  indicator,
  selected,
  onSelectionChange,
  onSettings,
  onRun,
  disabled = false,
}: IndicatorCardProps) {
  return (
    <Card 
      variant="outlined" 
      sx={{ 
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      <CardContent sx={{ flexGrow: 1, pb: 1 }}>
        <Box sx={{ display: 'flex', gap: 2, height: '100%' }}>
          {/* Checkbox on the left, vertically centered */}
          <Box sx={{ display: 'flex', alignItems: 'center' }}>
            <Checkbox
              checked={selected}
              onChange={(e) => onSelectionChange(indicator.id, e.target.checked)}
              size="small"
            />
          </Box>
          
          {/* Text content in the middle */}
          <Box sx={{ flexGrow: 1, minWidth: 0 }}>
            <Stack spacing={1}>
              
              <Box sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, flexGrow: 1 }}>
                  <Typography>
                    {indicator.name}
                  </Typography>
                  {indicator.version && (
                    <Chip 
                      label={`v${indicator.version}`} 
                      size="small" 
                      variant="outlined"
                      color="secondary"
                    />
                  )}
                </Box>
                
                {/* Buttons in upper right corner */}
                <Stack direction="row" spacing={1}>
                  <IconButton
                    size="small"
                    onClick={() => onSettings(indicator)}
                  >
                    <SettingsIcon fontSize="small" />
                  </IconButton>
                  
                  <IconButton
                    size="small"
                    onClick={() => onRun(indicator)}
                    disabled={disabled}
                  >
                    <PlayArrowIcon fontSize="small" />
                  </IconButton>
                </Stack>
              </Box>
              
              <Typography 
                variant="body2" 
                color="text.secondary"
              >
                {indicator.description}
              </Typography>
            </Stack>
          </Box>

        </Box>
      </CardContent>
    </Card>
  );
}
