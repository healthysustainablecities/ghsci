/**
 * Unified Loading Spinner Component
 *
 * Consolidated loading component to replace duplicated loading patterns
 * across the application.
 */

import { Box, CircularProgress, Skeleton, Typography } from '@mui/material';
import { memo } from 'react';
import type { LoadingSpinnerProps } from './types';

/**
 * Loading spinner component with consistent styling
 */
export const LoadingSpinner = memo(({
  size = 28,
  message,
  variant = 'spinner',
  skeletonLines = 3,
  centered = true,
  sx = {},
  visible = true,
}: LoadingSpinnerProps) => {
  if (!visible) return null;

  const content = variant === 'skeleton' ? (
    <Box sx={{ width: '100%', ...sx }}>
      {Array.from({ length: skeletonLines }).map((_, index) => (
        <Skeleton
          key={index}
          variant="text"
          width="100%"
          height={24}
          sx={{ mb: 1 }}
        />
      ))}
    </Box>
  ) : (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, ...sx }}>
      <CircularProgress size={size} />
      {message && (
        <Typography variant="body2" color="text.secondary">
          {message}
        </Typography>
      )}
    </Box>
  );

  if (!centered) return content;

  return (
    <Box
      sx={{
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        p: 2,
      }}
    >
      {content}
    </Box>
  );
});

/**
 * Inline loading spinner for small spaces
 */
export const InlineLoadingSpinner = memo(({
  size = 16,
  message,
  sx = {},
  visible = true,
}: Omit<LoadingSpinnerProps, 'centered' | 'variant' | 'skeletonLines'>) => {
  if (!visible) return null;

  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, ...sx }}>
      <CircularProgress size={size} />
      {message && (
        <Typography variant="caption" color="text.secondary">
          {message}
        </Typography>
      )}
    </Box>
  );
});

/**
 * Full page loading spinner
 */
export const FullPageLoadingSpinner = memo(({
  size = 48,
  message = 'Loading...',
  sx = {},
  visible = true,
}: Omit<LoadingSpinnerProps, 'centered' | 'variant' | 'skeletonLines'>) => {
  if (!visible) return null;

  return (
    <Box
      sx={{
        position: 'fixed',
        top: 0,
        left: 0,
        right: 0,
        bottom: 0,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        backgroundColor: 'rgba(255, 255, 255, 0.8)',
        zIndex: 9999,
        ...sx,
      }}
    >
      <CircularProgress size={size} />
      {message && (
        <Typography variant="h6" sx={{ mt: 2 }}>
          {message}
        </Typography>
      )}
    </Box>
  );
});
