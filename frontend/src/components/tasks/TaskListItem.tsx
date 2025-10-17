import {
    Cancel as CancelIcon,
    CheckCircle as CheckCircleIcon,
    Error as ErrorIcon,
    PlayArrow as PlayArrowIcon,
    Schedule as ScheduleIcon,
} from '@mui/icons-material';
import {
    Avatar,
    Box,
    LinearProgress,
    ListItem,
    ListItemButton,
    Stack,
    Typography,
} from '@mui/material';
import { memo } from 'react';
import type { JobResponse } from '../../generated/api';

export interface TaskListItemProps {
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

const TaskListItemComponent: React.FC<TaskListItemProps> = ({
  job,
  selected,
  showDivider,
  onSelect,
  indicatorName,
}) => {
  const hasProgress = typeof job.progress === 'number';
  // Convert progress from 0-1 range to 0-100 range for display
  const progressValue =
    job.status === 'completed' ? 100 : hasProgress ? Math.round((job.progress || 0) * 100) : 0;
  const progressLabel =
    job.status === 'completed'
      ? '100%'
      : hasProgress
        ? `${Math.round((job.progress || 0) * 100)}%`
        : '-';

  const statusIcon = getStatusIcon(job.status);
  const statusColor = getStatusColor(job.status);
  // Optional current step injected via SSE merge (not part of JobResponse schema)
  const currentStep = (job as any).lastStep as string | undefined;

  // Debug logging for status display
  if (import.meta.env.DEV) {
    console.log('🔍 TaskListItem render:', {
      jobId: job.id,
      status: job.status,
      currentStep: (job as any).currentStep,
      currentStepMessage: (job as any).currentStepMessage,
      progress: job.progress,
      fullJob: job
    });
  }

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
            px: 0,
            py: 0,
            borderRadius: 'inherit',
          }}
        >
          {/* Status Avatar - Smaller and more compact */}
          <Avatar
            sx={{
              width: 24,
              height: 24,
              mr: 2,
              bgcolor: `${statusColor}.main`,
              color: 'common.white',
            }}
          >
            {statusIcon}
          </Avatar>

          {/* Job Content */}
          <Box sx={{ flexGrow: 1, minWidth: 0 }}>
            <Stack spacing={0}>
              {/* Header Row - Indicator Name */}
              <Stack direction="row" spacing={1} alignItems="center">
                <Typography
                  variant="body2"
                  fontWeight="600"
                  noWrap
                  sx={{ flexGrow: 1 }}
                >
                  {indicatorName}
                </Typography>
              </Stack>

              {/* Progress Row - Compact with inline status */}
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
                <Box sx={{ display: 'flex', alignItems: 'center', gap: 0.5 }}>
                  {/* Show status message - FIXED WIDTH to prevent UI shifts */}
                  <Typography
                    variant="caption"
                    color={job.status === 'failed' ? 'error.main' : 'text.secondary'}
                    noWrap
                    sx={{
                      fontSize: '0.7rem',
                      minWidth: 100,
                      maxWidth: 100,
                      textAlign: 'right',
                    }}
                  >
                    {(() => {
                      if (job.status === 'failed') {
                        return 'Failed';
                      }
                      if (job.status === 'running' || job.status === 'queued' || job.status === 'pending') {
                        const message = (job as any).currentStepMessage;
                        const step = (job as any).currentStep;
                        if (message) {
                          return message.length > 20 ? message.substring(0, 20) + '...' : message;
                        }
                        if (step) {
                          return step.replace(/_/g, ' ');
                        }
                        return job.status.charAt(0).toUpperCase() + job.status.slice(1);
                      }
                      return '';
                    })()}
                  </Typography>
                  {/* Always show percentage */}
                  <Typography
                    variant="caption"
                    color="text.secondary"
                    sx={{ minWidth: 35, fontSize: '0.7rem' }}
                  >
                    {progressLabel}
                  </Typography>
                </Box>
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
      {showDivider && <></>}
    </>
  );
};

export const TaskListItem = memo(TaskListItemComponent);
