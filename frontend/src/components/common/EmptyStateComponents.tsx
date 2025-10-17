/**
 * Empty State Components
 * Provides helpful guidance when no data is available
 * Following modern MUI v7 and UX best practices
 */
import {
    Add as AddIcon,
    Assignment as AssignmentIcon,
    CloudUpload as CloudUploadIcon,
    Map as MapIcon,
    PlayArrow as PlayArrowIcon,
    Refresh as RefreshIcon,
    SearchOff as SearchOffIcon,
    Settings as SettingsIcon,
    Speed as SpeedIcon,
    Visibility as VisibilityIcon,
} from '@mui/icons-material';
import {
    Box,
    Button,
    Card,
    CardContent,
    Container,
    Paper,
    Stack,
    Typography,
} from '@mui/material';

interface EmptyStateProps {
  title: string;
  description: string;
  icon?: React.ReactNode;
  action?: {
    label: string;
    onClick: () => void;
    variant?: 'contained' | 'outlined' | 'text';
    color?: 'primary' | 'secondary';
    startIcon?: React.ReactNode;
  };
  secondaryAction?: {
    label: string;
    onClick: () => void;
    variant?: 'contained' | 'outlined' | 'text';
    color?: 'primary' | 'secondary';
    startIcon?: React.ReactNode;
  };
  illustration?: React.ReactNode;
  size?: 'compact' | 'normal' | 'large';
  variant?: 'default' | 'card' | 'minimal';
}

/**
 * Generic Empty State Component
 */
export function EmptyState({
  title,
  description,
  icon,
  action,
  secondaryAction,
  illustration,
  size = 'normal',
  variant = 'default',
}: EmptyStateProps) {
  const iconSize = size === 'compact' ? 48 : size === 'large' ? 80 : 64;
  const spacing = size === 'compact' ? 2 : size === 'large' ? 4 : 3;

  const content = (
    <Stack
      spacing={spacing}
      alignItems="center"
      textAlign="center"
      sx={{
        py: size === 'compact' ? 3 : size === 'large' ? 6 : 4,
        px: 2,
        maxWidth: 500,
        mx: 'auto',
      }}
    >
      {/* Icon or Illustration */}
      {illustration || (
        <Box
          sx={{
            fontSize: iconSize,
            color: 'text.disabled',
            mb: 1,
          }}
        >
          {icon || <SearchOffIcon fontSize="inherit" />}
        </Box>
      )}

      {/* Title */}
      <Typography
        variant={size === 'compact' ? 'h6' : size === 'large' ? 'h4' : 'h5'}
        component="h2"
        color="text.primary"
        fontWeight={600}
      >
        {title}
      </Typography>

      {/* Description */}
      <Typography
        variant={size === 'compact' ? 'body2' : 'body1'}
        color="text.secondary"
        sx={{
          maxWidth: size === 'compact' ? 300 : 400,
          lineHeight: 1.6,
        }}
      >
        {description}
      </Typography>

      {/* Actions */}
      {(action || secondaryAction) && (
        <Stack
          direction={{ xs: 'column', sm: 'row' }}
          spacing={2}
          alignItems="center"
          sx={{
            mt: size === 'compact' ? 2 : 3,
            width: '100%',
          }}
        >
          {action && (
            <Button
              variant={action.variant || 'contained'}
              color={action.color || 'primary'}
              onClick={action.onClick}
              startIcon={action.startIcon}
              size={size === 'compact' ? 'medium' : 'large'}
              sx={{
                width: { xs: '100%', sm: 'auto' },
                minWidth: { sm: 120 },
              }}
            >
              {action.label}
            </Button>
          )}

          {secondaryAction && (
            <Button
              variant={secondaryAction.variant || 'outlined'}
              color={secondaryAction.color || 'secondary'}
              onClick={secondaryAction.onClick}
              startIcon={secondaryAction.startIcon}
              size={size === 'compact' ? 'medium' : 'large'}
              sx={{
                width: { xs: '100%', sm: 'auto' },
                minWidth: { sm: 120 },
              }}
            >
              {secondaryAction.label}
            </Button>
          )}
        </Stack>
      )}
    </Stack>
  );

  if (variant === 'card') {
    return (
      <Card elevation={1}>
        <CardContent>{content}</CardContent>
      </Card>
    );
  }

  if (variant === 'minimal') {
    return content;
  }

  return (
    <Paper
      variant="outlined"
      sx={{
        borderRadius: 2,
        backgroundColor: theme => theme.vars.palette.background.default,
      }}
    >
      {content}
    </Paper>
  );
}

/**
 * Empty State for No Search Results
 */
export function NoSearchResults({
  searchTerm,
  onClearSearch,
  onRetry,
}: {
  searchTerm?: string;
  onClearSearch?: () => void;
  onRetry?: () => void;
}) {
  return (
    <EmptyState
      icon={<SearchOffIcon />}
      title="No results found"
      description={
        searchTerm
          ? `We couldn't find anything matching "${searchTerm}". Try adjusting your search terms or filters.`
          : 'No items match your current search criteria. Try adjusting your filters.'
      }
      action={
        onClearSearch
          ? {
              label: 'Clear Search',
              onClick: onClearSearch,
              startIcon: <RefreshIcon />,
            }
          : undefined
      }
      secondaryAction={
        onRetry
          ? {
              label: 'Retry',
              onClick: onRetry,
              variant: 'text',
              startIcon: <RefreshIcon />,
            }
          : undefined
      }
    />
  );
}

/**
 * Empty State for No Jobs
 */
export function NoJobs({
  onCreateJob,
  onRefresh,
  canCreate = true,
}: {
  onCreateJob?: () => void;
  onRefresh?: () => void;
  canCreate?: boolean;
}) {
  return (
    <EmptyState
      icon={<AssignmentIcon />}
      title="No tasks found"
      description="You don't have any analysis tasks yet. Create your first task to start analyzing spatial data and indicators."
      action={
        canCreate && onCreateJob
          ? {
              label: 'Create First Task',
              onClick: onCreateJob,
              startIcon: <AddIcon />,
            }
          : undefined
      }
      secondaryAction={
        onRefresh
          ? {
              label: 'Refresh',
              onClick: onRefresh,
              variant: 'outlined',
              startIcon: <RefreshIcon />,
            }
          : undefined
      }
    />
  );
}

/**
 * Empty State for No Indicators
 */
export function NoIndicators({
  onLoadIndicators,
  onRefresh,
}: {
  onLoadIndicators?: () => void;
  onRefresh?: () => void;
}) {
  return (
    <EmptyState
      icon={<SpeedIcon />}
      title="No indicators available"
      description="No spatial indicators are currently available. This might be due to a configuration issue or the indicators haven't been loaded yet."
      action={
        onLoadIndicators
          ? {
              label: 'Load Indicators',
              onClick: onLoadIndicators,
              startIcon: <PlayArrowIcon />,
            }
          : undefined
      }
      secondaryAction={
        onRefresh
          ? {
              label: 'Refresh',
              onClick: onRefresh,
              variant: 'outlined',
              startIcon: <RefreshIcon />,
            }
          : undefined
      }
    />
  );
}

/**
 * Empty State for No Geographic Region Selected
 */
export function NoGeographicRegion({
  onSelectRegion,
  onViewExamples,
}: {
  onSelectRegion?: () => void;
  onViewExamples?: () => void;
}) {
  return (
    <EmptyState
      icon={<MapIcon />}
      title="Select a geographic region"
      description="Choose a geographic area on the map to analyze. This will enable indicator calculations and spatial analysis for your selected region."
      action={
        onSelectRegion
          ? {
              label: 'Select Region',
              onClick: onSelectRegion,
              startIcon: <MapIcon />,
            }
          : undefined
      }
      secondaryAction={
        onViewExamples
          ? {
              label: 'View Examples',
              onClick: onViewExamples,
              variant: 'text',
              startIcon: <VisibilityIcon />,
            }
          : undefined
      }
      variant="card"
    />
  );
}

/**
 * Empty State for Configuration Needed
 */
export function ConfigurationNeeded({
  onConfigure,
  onHelp,
  title = 'Configuration required',
  description = 'Some settings need to be configured before you can use this feature. Please check your configuration and try again.',
}: {
  onConfigure?: () => void;
  onHelp?: () => void;
  title?: string;
  description?: string;
}) {
  return (
    <EmptyState
      icon={<SettingsIcon />}
      title={title}
      description={description}
      action={
        onConfigure
          ? {
              label: 'Configure Settings',
              onClick: onConfigure,
              startIcon: <SettingsIcon />,
            }
          : undefined
      }
      secondaryAction={
        onHelp
          ? {
              label: 'Get Help',
              onClick: onHelp,
              variant: 'text',
            }
          : undefined
      }
    />
  );
}

/**
 * Empty State for Upload/Import Data
 */
export function EmptyDataImport({
  onImportData,
  onViewFormats,
  supportedFormats = ['GeoJSON', 'Shapefile', 'CSV'],
}: {
  onImportData?: () => void;
  onViewFormats?: () => void;
  supportedFormats?: string[];
}) {
  return (
    <EmptyState
      icon={<CloudUploadIcon />}
      title="Import your data"
      description={`Upload your spatial data files to get started. Supported formats: ${supportedFormats.join(', ')}.`}
      action={
        onImportData
          ? {
              label: 'Import Data',
              onClick: onImportData,
              startIcon: <CloudUploadIcon />,
            }
          : undefined
      }
      secondaryAction={
        onViewFormats
          ? {
              label: 'Supported Formats',
              onClick: onViewFormats,
              variant: 'text',
            }
          : undefined
      }
      size="large"
    />
  );
}

/**
 * Centered Empty State Wrapper for full-page empty states
 */
export function CenteredEmptyState({
  children,
  maxWidth = 'sm',
}: {
  children: React.ReactNode;
  maxWidth?: 'xs' | 'sm' | 'md' | 'lg';
}) {
  return (
    <Container maxWidth={maxWidth}>
      <Box
        sx={{
          minHeight: '60vh',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          py: 4,
        }}
      >
        {children}
      </Box>
    </Container>
  );
}

export default {
  Empty: EmptyState,
  NoSearchResults,
  NoJobs,
  NoIndicators,
  NoGeographicRegion,
  ConfigurationNeeded,
  EmptyDataImport,
  CenteredWrapper: CenteredEmptyState,
};
