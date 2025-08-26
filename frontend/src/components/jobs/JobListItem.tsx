import { memo } from 'react';
import {
  ListItem,
  ListItemButton,
  LinearProgress,
  Typography,
  Box,
  Divider,
  Stack,
  Avatar,
} from '@mui/material';
import {
  CheckCircle as CheckCircleIcon,
  Schedule as ScheduleIcon,
  PlayArrow as PlayArrowIcon,
  Error as ErrorIcon,
  Cancel as CancelIcon,
} from '@mui/icons-material';
import type { JobResponse } from '../../generated/api';

export interface JobListItemProps {
  job: JobResponse;
  selected: boolean;
  showDivider: boolean;
  onSelect: (id: string) => void;
  indicatorName?: string;
}

// Helper functions
const getStatusIcon = (status: JobResponse['status']) => {
  switch (status) {
    case 'running':
      return <PlayArrowIcon />;
    case 'queued':
      return <ScheduleIcon />;
    case 'completed':
      return <CheckCircleIcon />;
    case 'failed':
    case 'error':
      return <ErrorIcon />;
    case 'cancelled':
      return <CancelIcon />;
    default:
      return <ScheduleIcon />;
  }
};

const getStatusColor = (
  status: JobResponse['status']
):
  | 'default'
  | 'primary'
  | 'secondary'
  | 'error'
  | 'info'
  | 'success'
  | 'warning' => {
  switch (status) {
    case 'running':
      return 'primary';
    case 'queued':
      return 'warning';
    case 'completed':
      return 'success';
    case 'failed':
    case 'error':
      return 'error';
    case 'cancelled':
      return 'default';
    default:
      return 'default';
  }
};

const formatTimestamp = (ts: number | string | null | undefined) => {
  if (!ts) return '-';
  try {
    const date = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
    return date.toLocaleString();
  } catch (error) {
    console.error('Error formatting timestamp:', ts, error);
    return '-';
  }
};

const formatDuration = (
  start?: number | string | null,
  end?: number | string | null
) => {
  if (!start) return '-';
  const startTime =
    typeof start === 'number' ? start : new Date(start).getTime() / 1000;
  const endTime = end
    ? typeof end === 'number'
      ? end
      : new Date(end).getTime() / 1000
    : Date.now() / 1000;
  const durationSeconds = endTime - startTime;
  if (durationSeconds < 1) return `${Math.round(durationSeconds * 1000)}ms`;
  const whole = Math.round(durationSeconds);
  if (whole < 60) return `${whole}s`;
  if (whole < 3600) return `${Math.round(whole / 60)}m`;
  return `${Math.round(whole / 3600)}h ${Math.round((whole % 3600) / 60)}m`;
};

const JobListItemComponent: React.FC<JobListItemProps> = ({
  job,
  selected,
  showDivider,
  onSelect,
  indicatorName,
}) => {
  // Use the indicator name passed from parent, or fallback to job ID
  const indicatorTitle = indicatorName;

  

  const hasProgress = typeof job.progress === 'number';
  const progressValue =
    job.status === 'completed' ? 100 : hasProgress ? job.progress || 0 : 0;
  const progressLabel =
    job.status === 'completed'
      ? '100%'
      : hasProgress
        ? `${Math.round(job.progress || 0)}%`
        : '-';

  const statusIcon = getStatusIcon(job.status);
  const statusColor = getStatusColor(job.status);

  
  // Format live duration for running jobs
  const displayDuration =
    job.status === 'running' && job.startedAt
      ? formatDuration(job.startedAt)
      : formatDuration(job.startedAt, job.finishedAt);

  return (
    <>
      <ListItem
        disablePadding
        sx={{
          borderRadius: 1.5,
          mb: 1,
          ...(selected && {
            bgcolor: 'action.selected',
            '& .MuiListItemButton-root': {
              bgcolor: 'transparent',
            },
          }),
        }}
      >
        <ListItemButton
          onClick={() => onSelect(job.id)}
          selected={selected}
          disableRipple
          sx={{
            px: 2,
            py: 1.5,
            borderRadius: 'inherit',
            minHeight: 72,
            '&.Mui-selected': {
              bgcolor: 'primary.50',
              borderLeft: theme => `4px solid ${theme.palette.primary.main}`,
            },
            '&:hover': {
              bgcolor: 'transparent',
            },
          }}
        >
          {/* Status Avatar - Smaller and more compact */}
          <Avatar
            sx={{
              width: 32,
              height: 32,
              mr: 2,
              bgcolor: `${statusColor}.main`,
              color: 'white',
            }}
          >
            {statusIcon}
          </Avatar>

          {/* Job Content */}
          <Box sx={{ flexGrow: 1, minWidth: 0 }}>
            <Stack spacing={0.5}>
              {/* Header Row - Indicator Name and Region */}
              <Stack direction="row" spacing={1} alignItems="center">
                <Typography
                  variant="body2"
                  fontWeight="600"
                  noWrap
                  sx={{ flexGrow: 1 }}
                >
                  {indicatorTitle}
                </Typography>
                
              </Stack>

              {/* Progress Row - Always Visible with Real-time Updates */}
              <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
                <LinearProgress
                  variant="determinate"
                  value={progressValue}
                  sx={{
                    flexGrow: 1,
                    height: 4,
                    borderRadius: 2,
                    bgcolor: 'action.hover',
                    transition: 'width 0.3s ease-in-out',
                  }}
                />
                <Typography
                  variant="caption"
                  color="text.secondary"
                  sx={{ minWidth: 35 }}
                >
                  {progressLabel}
                </Typography>
              </Box>

              {/* Meta Info Row - Compact single line */}
              <Stack
                direction="row"
                spacing={2}
                sx={{
                  color: 'text.secondary',
                  fontSize: '0.75rem',
                  overflow: 'hidden',
                }}
              >
                <Typography variant="caption" noWrap>
                  Started:{' '}
                  {formatTimestamp(
                    job.createdAt
                      ? new Date(job.createdAt).getTime() / 1000
                      : null
                  )}
                </Typography>
                <Typography variant="caption" noWrap>
                  Duration: {displayDuration}
                </Typography>
              </Stack>
            </Stack>
          </Box>
        </ListItemButton>
      </ListItem>
      {showDivider && <Divider />}
    </>
  );
};

export const JobListItem = memo(JobListItemComponent);
