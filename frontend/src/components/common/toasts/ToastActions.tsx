/**
 * Enhanced Toast Action Buttons
 * Features: Organized action groups, responsive design, MUI theme integration
 */

import {
  Box,
  Button,
  Stack,
  Typography,
  useMediaQuery,
  useTheme,
} from '@mui/material';
import { useCommonToasts } from '../../../hooks/useCommonToasts';
import {
  ADVANCED_TOAST_ACTIONS,
  COMMON_TOAST_ACTIONS,
  OPERATION_TOAST_ACTIONS,
  type ToastActionButtonConfig,
} from './ToastTypes';

interface ToastActionGroupProps {
  title: string;
  actions: ToastActionButtonConfig[];
  toasts: ReturnType<typeof useCommonToasts>;
}

function ToastActionGroup({ title, actions, toasts }: ToastActionGroupProps) {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

  const handleActionClick = (action: ToastActionButtonConfig) => {
    if (action.options?.action) {
      // Use the predefined action
      toasts.showToast(action.message, action.severity, action.options);
    } else {
      // Use the basic toast method
      toasts.showToast(action.message, action.severity, action.options);
    }
  };

  return (
    <Box>
      <Typography
        variant="subtitle2"
        color="text.secondary"
        sx={{
          mb: theme.spacing(1),
          fontWeight: 600,
          textTransform: 'uppercase',
          letterSpacing: 0.5,
        }}
      >
        {title}
      </Typography>
      <Stack
        direction={isMobile ? 'column' : 'row'}
        spacing={theme.spacing(1)}
        flexWrap="wrap"
        sx={{
          mb: theme.spacing(2),
        }}
      >
        {actions.map((action, index) => (
          <Button
            key={`${action.label}-${index}`}
            variant="outlined"
            size="small"
            onClick={() => handleActionClick(action)}
            sx={{
              minWidth: isMobile ? '100%' : 'auto',
              justifyContent: 'flex-start',
              textTransform: 'none',
              borderColor: theme.palette.divider,
              '&:hover': {
                borderColor: theme.vars.palette.primary.main,
                backgroundColor: `rgba(${theme.vars.palette.primary.mainChannel} / 0.08)`,
              },
            }}
          >
            {action.label}
          </Button>
        ))}
      </Stack>
    </Box>
  );
}

export function ToastActions() {
  const theme = useTheme();
  const toasts = useCommonToasts();
  const isMobile = useMediaQuery(theme.breakpoints.down('sm'));

  return (
    <Box
      sx={{
        p: theme.spacing(3),
        border: `1px solid ${theme.palette.divider}`,
        borderRadius: theme.shape.borderRadius,
        backgroundColor: theme.vars.palette.background.paper,
        boxShadow: theme.shadows[1],
        maxWidth: isMobile ? '100%' : theme.spacing(80),
        mx: 'auto',
      }}
    >
      <Typography
        variant="h6"
        component="h2"
        sx={{
          mb: theme.spacing(3),
          textAlign: 'center',
          color: theme.palette.text.primary,
          fontWeight: 600,
        }}
      >
        Toast Notification System
      </Typography>

      <Typography
        variant="body2"
        color="text.secondary"
        sx={{
          mb: theme.spacing(3),
          textAlign: 'center',
          lineHeight: 1.6,
        }}
      >
        Test different types of toast notifications with these action buttons.
        Each button demonstrates a specific toast variant and configuration.
      </Typography>

      <Stack spacing={theme.spacing(3)}>
        {/* Basic Toast Actions */}
        <ToastActionGroup
          title="Basic Notifications"
          actions={COMMON_TOAST_ACTIONS}
          toasts={toasts}
        />

        {/* Operation Toast Actions */}
        <ToastActionGroup
          title="Operation Feedback"
          actions={OPERATION_TOAST_ACTIONS}
          toasts={toasts}
        />

        {/* Advanced Toast Actions */}
        <ToastActionGroup
          title="Advanced Features"
          actions={ADVANCED_TOAST_ACTIONS}
          toasts={toasts}
        />

        {/* Custom Toast Examples */}
        <Box>
          <Typography
            variant="subtitle2"
            color="text.secondary"
            sx={{
              mb: theme.spacing(1),
              fontWeight: 600,
              textTransform: 'uppercase',
              letterSpacing: 0.5,
            }}
          >
            Custom Examples
          </Typography>
          <Stack
            direction={isMobile ? 'column' : 'row'}
            spacing={theme.spacing(1)}
            flexWrap="wrap"
          >
            <Button
              variant="outlined"
              size="small"
              onClick={() =>
                toasts.showSuccessWithAction(
                  'Profile updated successfully!',
                  'View Profile',
                  () => toasts.showInfo('Navigating to profile view...')
                )
              }
              sx={{
                minWidth: isMobile ? '100%' : 'auto',
                justifyContent: 'flex-start',
                textTransform: 'none',
                borderColor: theme.palette.divider,
                '&:hover': {
                  borderColor: theme.vars.palette.success.main,
                  backgroundColor: `rgba(${theme.vars.palette.success.mainChannel} / 0.08)`,
                },
              }}
            >
              Custom Success with Action
            </Button>
            <Button
              variant="outlined"
              size="small"
              onClick={() =>
                toasts.showToast('This is a custom positioned toast!', 'info', {
                  position: { vertical: 'top', horizontal: 'center' },
                  autoHideDuration: 10000,
                })
              }
              sx={{
                minWidth: isMobile ? '100%' : 'auto',
                justifyContent: 'flex-start',
                textTransform: 'none',
                borderColor: theme.palette.divider,
                '&:hover': {
                  borderColor: theme.vars.palette.info.main,
                  backgroundColor: `rgba(${theme.vars.palette.info.mainChannel} / 0.08)`,
                },
              }}
            >
              Custom Position & Duration
            </Button>
            <Button
              variant="outlined"
              size="small"
              onClick={() =>
                toasts.showToast(
                  'This toast will stay until you close it manually.',
                  'warning',
                  { persistent: true }
                )
              }
              sx={{
                minWidth: isMobile ? '100%' : 'auto',
                justifyContent: 'flex-start',
                textTransform: 'none',
                borderColor: theme.palette.divider,
                '&:hover': {
                  borderColor: theme.vars.palette.warning.main,
                  backgroundColor: `rgba(${theme.vars.palette.warning.mainChannel} / 0.08)`,
                },
              }}
            >
              Persistent Toast
            </Button>
          </Stack>
        </Box>

        {/* Clear All Button */}
        <Box sx={{ textAlign: 'center', pt: theme.spacing(2) }}>
          <Button
            variant="contained"
            color="secondary"
            onClick={() => toasts.clearToasts?.()}
            sx={{
              textTransform: 'none',
              px: theme.spacing(3),
              py: theme.spacing(1),
            }}
          >
            Clear All Toasts
          </Button>
        </Box>
      </Stack>
    </Box>
  );
}

export default ToastActions;
