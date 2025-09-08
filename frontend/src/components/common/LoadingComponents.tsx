/**
 * Loading Components and Progress Indicators
 * Provides consistent loading feedback throughout the application
 */
import {
  Cancel as CancelIcon,
  Refresh as RefreshIcon,
} from '@mui/icons-material';
import {
  Backdrop,
  Box,
  Button,
  Chip,
  CircularProgress,
  Fade,
  LinearProgress,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import React from 'react';

/**
 * Full-screen loading overlay
 */
interface LoadingOverlayProps {
  open: boolean;
  message?: string;
  progress?: number;
  onCancel?: () => void;
  cancelLabel?: string;
  size?: 'small' | 'medium' | 'large';
}

export function LoadingOverlay({
  open,
  message = 'Loading...',
  progress,
  onCancel,
  cancelLabel = 'Cancel',
  size = 'medium',
}: LoadingOverlayProps) {
  const circularSize = size === 'small' ? 32 : size === 'large' ? 60 : 48;

  return (
    <Backdrop
      sx={{
        color: theme => theme.vars.palette.common.white,
        zIndex: theme => theme.zIndex.drawer + 1,
        backdropFilter: 'blur(2px)',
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
            <Typography variant="h6" component="div" textAlign="center">
              {message}
            </Typography>

            {/* Progress Bar for determinate progress */}
            {progress !== undefined && (
              <Box sx={{ width: '100%' }}>
                <LinearProgress
                  variant="determinate"
                  value={progress}
                  sx={{
                    height: 8,
                    borderRadius: 4,
                  }}
                />
              </Box>
            )}

            {/* Cancel Button */}
            {onCancel && (
              <Button
                variant="outlined"
                color="secondary"
                onClick={onCancel}
                startIcon={<CancelIcon />}
                size="small"
              >
                {cancelLabel}
              </Button>
            )}
          </Stack>
        </Paper>
      </Fade>
    </Backdrop>
  );
}

/**
 * Inline loading indicator
 */
interface InlineLoaderProps {
  size?: 'small' | 'medium' | 'large';
  message?: string;
  progress?: number;
  variant?: 'circular' | 'linear';
  color?: 'primary' | 'secondary' | 'inherit';
  fullWidth?: boolean;
}

export function InlineLoader({
  size = 'medium',
  message,
  progress,
  variant = 'circular',
  color = 'primary',
  fullWidth = false,
}: InlineLoaderProps) {
  const circularSize = size === 'small' ? 20 : size === 'large' ? 40 : 24;

  const content = (
    <Stack
      direction={variant === 'linear' ? 'column' : 'row'}
      spacing={2}
      alignItems="center"
      sx={{
        p: 2,
        ...(fullWidth && { width: '100%' }),
      }}
    >
      {variant === 'circular' && (
        <Box sx={{ position: 'relative', display: 'inline-flex' }}>
          <CircularProgress
            size={circularSize}
            variant={progress !== undefined ? 'determinate' : 'indeterminate'}
            value={progress}
            color={color}
          />
          {progress !== undefined && (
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
                fontSize="0.6rem"
              >
                {`${Math.round(progress)}%`}
              </Typography>
            </Box>
          )}
        </Box>
      )}

      {message && (
        <Typography
          variant={size === 'small' ? 'body2' : 'body1'}
          color="text.secondary"
          sx={{
            ...(variant === 'linear' && { textAlign: 'center', width: '100%' }),
          }}
        >
          {message}
        </Typography>
      )}

      {variant === 'linear' && (
        <Box sx={{ width: '100%' }}>
          <LinearProgress
            variant={progress !== undefined ? 'determinate' : 'indeterminate'}
            value={progress}
            color={color}
            sx={{
              height: size === 'small' ? 4 : size === 'large' ? 8 : 6,
              borderRadius: 2,
            }}
          />
        </Box>
      )}
    </Stack>
  );

  return fullWidth ? (
    <Box sx={{ width: '100%', display: 'flex', justifyContent: 'center' }}>
      {content}
    </Box>
  ) : (
    content
  );
}

/**
 * Progress indicator with steps
 */
interface StepProgressProps {
  currentStep: number;
  totalSteps: number;
  stepLabel?: string;
  stepDescription?: string;
  onCancel?: () => void;
  variant?: 'compact' | 'detailed';
}

export function StepProgress({
  currentStep,
  totalSteps,
  stepLabel,
  stepDescription,
  onCancel,
  variant = 'detailed',
}: StepProgressProps) {
  const progress = (currentStep / totalSteps) * 100;

  return (
    <Box sx={{ width: '100%', p: variant === 'detailed' ? 3 : 2 }}>
      <Stack spacing={variant === 'detailed' ? 3 : 2}>
        {/* Progress Header */}
        <Box>
          <Stack
            direction="row"
            justifyContent="space-between"
            alignItems="center"
            sx={{ mb: 1 }}
          >
            <Typography
              variant={variant === 'detailed' ? 'h6' : 'body1'}
              component="div"
            >
              {stepLabel || `Step ${currentStep} of ${totalSteps}`}
            </Typography>
            <Chip
              label={`${currentStep}/${totalSteps}`}
              size="small"
              color="primary"
              variant="outlined"
            />
          </Stack>

          {stepDescription && variant === 'detailed' && (
            <Typography variant="body2" color="text.secondary">
              {stepDescription}
            </Typography>
          )}
        </Box>

        {/* Progress Bar */}
        <Box>
          <LinearProgress
            variant="determinate"
            value={progress}
            sx={{
              height: variant === 'detailed' ? 8 : 6,
              borderRadius: 4,
              backgroundColor: theme => theme.vars.palette.action.hover,
            }}
          />
          <Typography
            variant="caption"
            color="text.secondary"
            sx={{ mt: 0.5, display: 'block' }}
          >
            {Math.round(progress)}% complete
          </Typography>
        </Box>

        {/* Actions */}
        {onCancel && variant === 'detailed' && (
          <Box sx={{ display: 'flex', justifyContent: 'flex-end' }}>
            <Button
              variant="outlined"
              color="secondary"
              onClick={onCancel}
              startIcon={<CancelIcon />}
              size="small"
            >
              Cancel
            </Button>
          </Box>
        )}
      </Stack>
    </Box>
  );
}

/**
 * Skeleton-style loading placeholder
 */
interface LoadingPlaceholderProps {
  lines?: number;
  width?: string | number;
  height?: string | number;
  variant?: 'text' | 'rectangular' | 'circular';
  animation?: 'pulse' | 'wave' | false;
}

export function LoadingPlaceholder({
  lines = 3,
  width = '100%',
  height = 20,
  variant = 'text',
  animation = 'wave',
}: LoadingPlaceholderProps) {
  return (
    <Stack spacing={1}>
      {Array.from({ length: lines }).map((_, index) => (
        <Box
          key={index}
          sx={{
            width: index === lines - 1 ? '70%' : width,
            height,
            backgroundColor: theme => theme.vars.palette.action.hover,
            borderRadius:
              variant === 'circular'
                ? '50%'
                : variant === 'rectangular'
                  ? 1
                  : 0.5,
            ...(animation && {
              animation:
                animation === 'pulse'
                  ? 'pulse 1.5s ease-in-out infinite'
                  : 'wave 1.6s linear infinite',
            }),
          }}
        />
      ))}
    </Stack>
  );
}

/**
 * Button with loading state
 */
interface LoadingButtonProps {
  loading: boolean;
  children: React.ReactNode;
  loadingText?: string;
  variant?: 'text' | 'outlined' | 'contained';
  color?: 'primary' | 'secondary' | 'success' | 'error' | 'info' | 'warning';
  size?: 'small' | 'medium' | 'large';
  onClick?: () => void;
  disabled?: boolean;
  startIcon?: React.ReactNode;
  endIcon?: React.ReactNode;
  fullWidth?: boolean;
}

export function LoadingButton({
  loading,
  children,
  loadingText,
  variant = 'contained',
  color = 'primary',
  size = 'medium',
  onClick,
  disabled,
  startIcon,
  endIcon,
  fullWidth,
  ...props
}: LoadingButtonProps) {
  const loadingSize = size === 'small' ? 16 : size === 'large' ? 24 : 20;

  return (
    <Button
      variant={variant}
      color={color}
      size={size}
      onClick={onClick}
      disabled={disabled || loading}
      startIcon={
        loading ? (
          <CircularProgress size={loadingSize} color="inherit" />
        ) : (
          startIcon
        )
      }
      endIcon={!loading ? endIcon : undefined}
      fullWidth={fullWidth}
      {...props}
    >
      {loading ? loadingText || 'Loading...' : children}
    </Button>
  );
}

/**
 * Retry component for failed operations
 */
interface RetryComponentProps {
  onRetry: () => void;
  message?: string;
  retryText?: string;
  disabled?: boolean;
  variant?: 'button' | 'inline';
}

export function RetryComponent({
  onRetry,
  message = 'Something went wrong. Please try again.',
  retryText = 'Retry',
  disabled = false,
  variant = 'button',
}: RetryComponentProps) {
  if (variant === 'inline') {
    return (
      <Stack direction="row" spacing={2} alignItems="center" sx={{ py: 1 }}>
        <Typography variant="body2" color="text.secondary">
          {message}
        </Typography>
        <Button
          size="small"
          onClick={onRetry}
          disabled={disabled}
          startIcon={<RefreshIcon />}
        >
          {retryText}
        </Button>
      </Stack>
    );
  }

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        py: 4,
        textAlign: 'center',
      }}
    >
      <Typography variant="body1" color="text.secondary" sx={{ mb: 2 }}>
        {message}
      </Typography>
      <Button
        variant="outlined"
        onClick={onRetry}
        disabled={disabled}
        startIcon={<RefreshIcon />}
      >
        {retryText}
      </Button>
    </Box>
  );
}

export default {
  Overlay: LoadingOverlay,
  Inline: InlineLoader,
  StepProgress,
  Placeholder: LoadingPlaceholder,
  Button: LoadingButton,
  Retry: RetryComponent,
};
