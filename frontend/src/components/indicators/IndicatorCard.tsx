import { 
  Card, 
  CardContent, 
  CardActions, 
  Typography, 
  FormControlLabel, 
  Checkbox, 
  Chip, 
  Box,
  CardActionArea,
  Stack,
  Avatar,
  IconButton,
  Tooltip,
  Fade,
} from '@mui/material';
import {
  Science as ScienceIcon,
  Analytics as AnalyticsIcon,
  CheckCircle as CheckCircleIcon,
  Info as InfoIcon,
} from '@mui/icons-material';
import type { IndicatorBasic } from '../../types/api';

interface IndicatorCardProps {
  indicator: IndicatorBasic;
  selected: boolean;
  onSelectionChange: (selected: boolean) => void;
  onShowDetails?: () => void;
  compact?: boolean;
}

// Helper function to get indicator icon based on category or type
const getIndicatorIcon = (indicator: IndicatorBasic) => {
  // You can extend this logic based on indicator.category or other properties
  if (indicator.name.toLowerCase().includes('population')) {
    return <AnalyticsIcon />;
  }
  return <ScienceIcon />;
};

// Helper function to get category color
const getCategoryColor = (indicator: IndicatorBasic): 'default' | 'primary' | 'secondary' | 'error' | 'info' | 'success' | 'warning' => {
  // For now, use a simple heuristic based on indicator name
  const name = indicator.name.toLowerCase();
  if (name.includes('population')) return 'primary';
  if (name.includes('network') || name.includes('transport')) return 'info';
  if (name.includes('access')) return 'success';
  if (name.includes('environment') || name.includes('green')) return 'secondary';
  return 'default';
};

export default function IndicatorCard({ 
  indicator, 
  selected, 
  onSelectionChange,
  onShowDetails,
  compact = false,
}: IndicatorCardProps) {
  const indicatorIcon = getIndicatorIcon(indicator);
  const categoryColor = getCategoryColor(indicator);

  return (
    <Card 
      variant={selected ? "elevation" : "outlined"}
      elevation={selected ? 4 : 0}
      sx={{ 
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        position: 'relative',
        transition: 'all 0.3s cubic-bezier(0.4, 0, 0.2, 1)',
        transform: selected ? 'translateY(-4px)' : 'translateY(0)',
        '&:hover': {
          transform: selected ? 'translateY(-6px)' : 'translateY(-2px)',
          boxShadow: (theme) => theme.shadows[8],
        },
        ...(selected && {
          bgcolor: 'primary.50',
          borderColor: 'primary.main',
          borderWidth: 2,
        }),
      }}
    >
      {/* Selection Indicator */}
      <Fade in={selected}>
        <Box
          sx={{
            position: 'absolute',
            top: 12,
            right: 12,
            zIndex: 1,
          }}
        >
          <Avatar
            sx={{
              width: 24,
              height: 24,
              bgcolor: 'primary.main',
              color: 'white',
            }}
          >
            <CheckCircleIcon sx={{ fontSize: 16 }} />
          </Avatar>
        </Box>
      </Fade>

      <CardActionArea
        onClick={() => onSelectionChange(!selected)}
        sx={{ 
          flexGrow: 1,
          display: 'flex',
          flexDirection: 'column',
          alignItems: 'stretch',
          justifyContent: 'flex-start',
        }}
      >
        <CardContent sx={{ flexGrow: 1, p: compact ? 2 : 3 }}>
          <Stack spacing={compact ? 1 : 2}>
            {/* Header with Icon */}
            <Stack direction="row" spacing={2} alignItems="flex-start">
              <Avatar
                sx={{
                  width: compact ? 32 : 40,
                  height: compact ? 32 : 40,
                  bgcolor: `${categoryColor}.main`,
                  color: 'white',
                }}
              >
                {indicatorIcon}
              </Avatar>
              
              <Box sx={{ flexGrow: 1, minWidth: 0 }}>
                <Typography 
                  variant={compact ? "subtitle2" : "h6"} 
                  fontWeight="600"
                  gutterBottom
                  sx={{
                    display: '-webkit-box',
                    WebkitLineClamp: 2,
                    WebkitBoxOrient: 'vertical',
                    overflow: 'hidden',
                  }}
                >
                  {indicator.name}
                </Typography>
                
                {indicator.units && (
                  <Chip 
                    label={indicator.units}
                    size="small"
                    variant="outlined"
                    sx={{ 
                      height: 20,
                      fontSize: '0.7rem',
                      color: 'text.secondary',
                      borderColor: 'text.disabled',
                    }}
                  />
                )}
              </Box>
            </Stack>
            
            {/* Description */}
            {indicator.description && (
              <Typography 
                variant="body2" 
                color="text.secondary"
                sx={{
                  display: '-webkit-box',
                  WebkitLineClamp: compact ? 2 : 3,
                  WebkitBoxOrient: 'vertical',
                  overflow: 'hidden',
                  lineHeight: 1.4,
                }}
              >
                {indicator.description}
              </Typography>
            )}

            {/* Tags and Version */}
            <Stack direction="row" spacing={1} flexWrap="wrap" useFlexGap>
              <Chip 
                label={categoryColor}
                size="small"
                color={categoryColor}
                variant="outlined"
              />
              {indicator.version && (
                <Chip 
                  label={`v${indicator.version}`}
                  size="small"
                  variant="outlined"
                  sx={{ 
                    bgcolor: 'background.default',
                    fontSize: '0.7rem',
                  }}
                />
              )}
            </Stack>
          </Stack>
        </CardContent>
      </CardActionArea>

      {/* Actions */}
      <CardActions sx={{ 
        p: compact ? 1 : 2, 
        pt: 0,
        justifyContent: 'space-between',
        minHeight: compact ? 40 : 48,
      }}>
        <FormControlLabel
          control={
            <Checkbox
              checked={selected}
              onChange={(e) => {
                e.stopPropagation();
                onSelectionChange(e.target.checked);
              }}
              color="primary"
              size={compact ? "small" : "medium"}
            />
          }
          label={
            <Typography variant={compact ? "caption" : "body2"} color="text.secondary">
              {selected ? 'Selected' : 'Select'}
            </Typography>
          }
          sx={{ mr: 'auto' }}
        />
        
        <Stack direction="row" spacing={1} alignItems="center">
          <IndicatorRunButton 
            indicator={indicator} 
            onJobCreated={onJobCreated}
          />
          
          {onShowDetails && (
            <Tooltip title="View details">
              <IconButton
                size="small"
                onClick={(e) => {
                  e.stopPropagation();
                  onShowDetails();
                }}
                sx={{ color: 'text.secondary' }}
              >
                <InfoIcon fontSize="small" />
              </IconButton>
            </Tooltip>
          )}
        </Stack>
      </CardActions>
    </Card>
  );
}
