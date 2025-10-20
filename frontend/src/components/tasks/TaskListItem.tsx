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
import { formatDuration, formatTimestamp } from '../../utils/dateFormatting';
import { getStatusColor, getStatusIcon } from '../../utils/statusHelpers';
import { hasProperty, isString } from '../../utils/typeGuards';

export interface TaskListItemProps {
  job: JobResponse;
  selected: boolean;
  showDivider: boolean;
  onSelect: (id: string) => void;
  indicatorName?: string;
}

// Helper functions now imported from utilities

function TaskListItemComponent({
  job,
  selected,
  showDivider,
  onSelect,
  indicatorName,
}: TaskListItemProps) {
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
  const currentStep = hasProperty(job, 'lastStep') && isString(job.lastStep) ? job.lastStep : undefined;

  // Debug logging for status display
  if (import.meta.env.DEV) {
    console.log('TaskListItem render:', {
      jobId: job.id,
      status: job.status,
      currentStep: (job as any).currentStep,
      currentStepMessage: (job as any).currentStepMessage,
      progress: job.progress,
      fullJob: job,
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
                        const message = hasProperty(job, 'currentStepMessage') && isString(job.currentStepMessage) ? job.currentStepMessage : undefined;
                        const step = hasProperty(job, 'currentStep') && isString(job.currentStep) ? job.currentStep : undefined;
                        if (message) {
                          return message.length > 20 ? `${message.substring(0, 20)}...` : message;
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
