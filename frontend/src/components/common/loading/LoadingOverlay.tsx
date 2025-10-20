/**
 * Unified Loading Overlay Component
 *
 * Single implementation to replace multiple conflicting LoadingOverlay exports
 */

import { Cancel as CancelIcon } from '@mui/icons-material';
import {
    Backdrop,
    Box,
    Button,
    CircularProgress,
    Fade,
    Paper,
    Stack,
    Typography,
} from '@mui/material';
import { memo } from 'react';
import type { LoadingOverlayProps } from './types';

/**
 * Full-screen loading overlay with progress and cancel functionality
 */
export const LoadingOverlay = memo(({
  open,
  message = 'Loading...',
  progress,
  onCancel,
  cancelLabel = 'Cancel',
  size = 'medium',
  sx = {},
}: LoadingOverlayProps) => {
  if (!open) return null;

  const circularSize = size === 'small' ? 32 : size === 'large' ? 60 : 48;

  return (
    <Backdrop
      sx={{
        color: theme => theme.vars.palette.common.white,
        zIndex: theme => theme.zIndex.drawer + 1,
        backdropFilter: 'blur(2px)',
        ...sx,
      }}
      open={open}
    >
      <Fade in={open}>
        <Paper
          elevation={8}
          sx={{
            p: 4,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            minWidth: 300,
            maxWidth: 500,
            mx: 2,
          }}
        >
          <Stack spacing={3} alignItems="center" sx={{ width: '100%' }}>
            {/* Progress Indicator */}
            {progress !== undefined ? (
              <Box sx={{ position: 'relative', display: 'inline-flex' }}>
                <CircularProgress
                  variant="determinate"
                  value={progress}
                  size={circularSize}
                  thickness={4}
                />
                <Box
                  sx={{
                    top: 0,
                    left: 0,
                    bottom: 0,
                    right: 0,
                    position: 'absolute',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                  }}
                >
                  <Typography
                    variant="caption"
                    component="div"
                    color="text.secondary"
                    fontWeight="bold"
                  >
                    {`${Math.round(progress)}%`}
                  </Typography>
                </Box>
              </Box>
            ) : (
              <CircularProgress size={circularSize} thickness={4} />
            )}

            {/* Message */}
            <Typography variant="h6" align="center">
              {message}
            </Typography>

            {/* Cancel Button */}
            {onCancel && (
              <Button
                variant="outlined"
                startIcon={<CancelIcon />}
                onClick={onCancel}
                sx={{ mt: 1 }}
              >
                {cancelLabel}
              </Button>
            )}
          </Stack>
        </Paper>
      </Fade>
    </Backdrop>
  );
});
