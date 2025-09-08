/**
 * Form Feedback Components
 * Provides enhanced validation feedback and form UX
 * Following modern MUI v7 and accessibility best practices
 */
import {
  CheckCircle as CheckCircleIcon,
  Close as CloseIcon,
  Error as ErrorIcon,
  Info as InfoIcon,
  Visibility as VisibilityIcon,
  VisibilityOff as VisibilityOffIcon,
  Warning as WarningIcon,
} from '@mui/icons-material';
import {
  Alert,
  AlertTitle,
  Box,
  Chip,
  CircularProgress,
  Collapse,
  Fade,
  FormHelperText,
  IconButton,
  LinearProgress,
  Paper,
  Stack,
  Typography,
} from '@mui/material';
import { useState } from 'react';

/**
 * Enhanced Form Field with Validation Feedback
 */
interface FormFieldFeedbackProps {
  error?: string;
  warning?: string;
  success?: string;
  info?: string;
  loading?: boolean;
  showValidationIcon?: boolean;
  maxLength?: number;
  currentLength?: number;
  required?: boolean;
  children: React.ReactNode;
}

export function FormFieldFeedback({
  error,
  warning,
  success,
  info,
  loading = false,
  showValidationIcon = true,
  maxLength,
  currentLength,
  required = false,
  children,
}: FormFieldFeedbackProps) {
  const hasError = Boolean(error);
  const hasWarning = Boolean(warning);
  const hasSuccess = Boolean(success);
  const hasInfo = Boolean(info);
  const hasMessage = hasError || hasWarning || hasSuccess || hasInfo;

  // Determine the primary state
  // const state = hasError ? 'error' : hasWarning ? 'warning' : hasSuccess ? 'success' : 'default';

  const getMessage = () => {
    if (hasError) return error;
    if (hasWarning) return warning;
    if (hasSuccess) return success;
    if (hasInfo) return info;
    return null;
  };

  const getIcon = () => {
    if (loading) return <CircularProgress size={16} />;
    if (hasError) return <ErrorIcon fontSize="small" color="error" />;
    if (hasWarning) return <WarningIcon fontSize="small" color="warning" />;
    if (hasSuccess) return <CheckCircleIcon fontSize="small" color="success" />;
    if (hasInfo) return <InfoIcon fontSize="small" color="info" />;
    return null;
  };

  return (
    <Box>
      <Box sx={{ position: 'relative' }}>
        {children}

        {/* Loading overlay */}
        {loading && (
          <Fade in={loading}>
            <Box
              sx={{
                position: 'absolute',
                top: 0,
                left: 0,
                right: 0,
                bottom: 0,
                backgroundColor: theme =>
                  theme.vars.palette.action.disabledBackground,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                borderRadius: 1,
              }}
            >
              <CircularProgress size={24} />
            </Box>
          </Fade>
        )}

        {/* Validation icon */}
        {showValidationIcon &&
          !loading &&
          (hasError || hasWarning || hasSuccess) && (
            <Box
              sx={{
                position: 'absolute',
                right: 12,
                top: '50%',
                transform: 'translateY(-50%)',
                pointerEvents: 'none',
              }}
            >
              {getIcon()}
            </Box>
          )}
      </Box>

      {/* Character count */}
      {maxLength && currentLength !== undefined && (
        <Box sx={{ display: 'flex', justifyContent: 'flex-end', mt: 0.5 }}>
          <Typography
            variant="caption"
            color={currentLength > maxLength ? 'error' : 'text.secondary'}
            sx={{ fontSize: '0.75rem' }}
          >
            {currentLength}/{maxLength}
          </Typography>
        </Box>
      )}

      {/* Feedback message */}
      <Collapse in={hasMessage}>
        <FormHelperText
          error={hasError}
          sx={{
            mt: 1,
            mx: 0,
            display: 'flex',
            alignItems: 'flex-start',
            gap: 0.5,
            color: hasWarning
              ? 'warning.main'
              : hasSuccess
                ? 'success.main'
                : hasInfo
                  ? 'info.main'
                  : undefined,
          }}
        >
          {!showValidationIcon && getIcon()}
          <Box component="span" sx={{ flexGrow: 1 }}>
            {getMessage()}
            {required && hasError && (
              <Chip
                label="Required"
                size="small"
                color="error"
                variant="outlined"
                sx={{ ml: 1, height: 20, fontSize: '0.65rem' }}
              />
            )}
          </Box>
        </FormHelperText>
      </Collapse>
    </Box>
  );
}

/**
 * Form Section with Progress Indicator
 */
interface FormSectionProgressProps {
  title: string;
  description?: string;
  currentStep: number;
  totalSteps: number;
  error?: string;
  children: React.ReactNode;
}

export function FormSectionProgress({
  title,
  description,
  currentStep,
  totalSteps,
  error,
  children,
}: FormSectionProgressProps) {
  const progress = (currentStep / totalSteps) * 100;
  const isComplete = currentStep >= totalSteps;

  return (
    <Paper
      variant="outlined"
      sx={{
        p: 3,
        borderRadius: 2,
        ...(error && {
          borderColor: 'error.main',
          backgroundColor: 'error.light',
          backgroundImage:
            'linear-gradient(rgba(255, 255, 255, 0.9), rgba(255, 255, 255, 0.9))',
        }),
        ...(isComplete && {
          borderColor: 'success.main',
          backgroundColor: 'success.light',
          backgroundImage:
            'linear-gradient(rgba(255, 255, 255, 0.9), rgba(255, 255, 255, 0.9))',
        }),
      }}
    >
      <Stack spacing={2}>
        {/* Header */}
        <Box>
          <Stack direction="row" alignItems="center" spacing={2} sx={{ mb: 1 }}>
            <Typography variant="h6" component="h3" sx={{ flexGrow: 1 }}>
              {title}
            </Typography>

            {isComplete ? (
              <CheckCircleIcon color="success" />
            ) : error ? (
              <ErrorIcon color="error" />
            ) : (
              <Chip
                label={`${currentStep}/${totalSteps}`}
                size="small"
                color="primary"
                variant="outlined"
              />
            )}
          </Stack>

          {description && (
            <Typography variant="body2" color="text.secondary">
              {description}
            </Typography>
          )}
        </Box>

        {/* Progress */}
        <Box>
          <LinearProgress
            variant="determinate"
            value={progress}
            color={error ? 'error' : isComplete ? 'success' : 'primary'}
            sx={{
              height: 6,
              borderRadius: 3,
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

        {/* Error */}
        {error && (
          <Alert severity="error" variant="outlined">
            {error}
          </Alert>
        )}

        {/* Content */}
        <Box>{children}</Box>
      </Stack>
    </Paper>
  );
}

/**
 * Password Field with Strength Indicator
 */
interface PasswordStrengthProps {
  password: string;
  showPassword: boolean;
  onToggleVisibility: () => void;
  requirements?: {
    minLength?: number;
    requireUppercase?: boolean;
    requireLowercase?: boolean;
    requireNumbers?: boolean;
    requireSpecial?: boolean;
  };
}

export function PasswordStrengthIndicator({
  password,
  showPassword,
  onToggleVisibility,
  requirements = {
    minLength: 8,
    requireUppercase: true,
    requireLowercase: true,
    requireNumbers: true,
    requireSpecial: false,
  },
}: PasswordStrengthProps) {
  const checks = [
    {
      label: `At least ${requirements.minLength} characters`,
      met: password.length >= (requirements.minLength || 8),
      required: true,
    },
    {
      label: 'Uppercase letter (A-Z)',
      met: /[A-Z]/.test(password),
      required: requirements.requireUppercase,
    },
    {
      label: 'Lowercase letter (a-z)',
      met: /[a-z]/.test(password),
      required: requirements.requireLowercase,
    },
    {
      label: 'Number (0-9)',
      met: /\d/.test(password),
      required: requirements.requireNumbers,
    },
    {
      label: 'Special character (!@#$%^&*)',
      met: /[!@#$%^&*(),.?":{}|<>]/.test(password),
      required: requirements.requireSpecial,
    },
  ].filter(check => check.required);

  const metRequirements = checks.filter(check => check.met).length;
  const strength = metRequirements / checks.length;

  const getStrengthColor = () => {
    if (strength < 0.3) return 'error';
    if (strength < 0.7) return 'warning';
    return 'success';
  };

  const getStrengthLabel = () => {
    if (strength < 0.3) return 'Weak';
    if (strength < 0.7) return 'Medium';
    return 'Strong';
  };

  return (
    <Stack spacing={2}>
      {/* Strength indicator */}
      {password.length > 0 && (
        <Box>
          <Stack direction="row" alignItems="center" spacing={2} sx={{ mb: 1 }}>
            <Typography variant="caption" color="text.secondary">
              Password strength:
            </Typography>
            <Typography
              variant="caption"
              color={`${getStrengthColor()}.main`}
              fontWeight={600}
            >
              {getStrengthLabel()}
            </Typography>
          </Stack>

          <LinearProgress
            variant="determinate"
            value={strength * 100}
            color={getStrengthColor() as 'error' | 'warning' | 'success'}
            sx={{
              height: 4,
              borderRadius: 2,
              backgroundColor: 'grey.200',
            }}
          />
        </Box>
      )}

      {/* Requirements checklist */}
      {password.length > 0 && (
        <Box>
          <Typography
            variant="caption"
            color="text.secondary"
            sx={{ mb: 1, display: 'block' }}
          >
            Requirements:
          </Typography>
          <Stack spacing={0.5}>
            {checks.map((check, index) => (
              <Stack
                key={index}
                direction="row"
                alignItems="center"
                spacing={1}
              >
                {check.met ? (
                  <CheckCircleIcon
                    sx={{ fontSize: 16, color: 'success.main' }}
                  />
                ) : (
                  <Box
                    sx={{
                      width: 16,
                      height: 16,
                      borderRadius: '50%',
                      border: 2,
                      borderColor: theme => theme.vars.palette.divider,
                    }}
                  />
                )}
                <Typography
                  variant="caption"
                  color={check.met ? 'success.main' : 'text.secondary'}
                  sx={{ textDecoration: check.met ? 'none' : undefined }}
                >
                  {check.label}
                </Typography>
              </Stack>
            ))}
          </Stack>
        </Box>
      )}

      {/* Password visibility toggle */}
      <Box sx={{ display: 'flex', justifyContent: 'flex-end' }}>
        <IconButton
          onClick={onToggleVisibility}
          size="small"
          aria-label={showPassword ? 'Hide password' : 'Show password'}
        >
          {showPassword ? <VisibilityOffIcon /> : <VisibilityIcon />}
        </IconButton>
      </Box>
    </Stack>
  );
}

/**
 * Form Summary with Validation Status
 */
interface FormSummaryProps {
  title?: string;
  errors: string[];
  warnings: string[];
  onDismissError?: (index: number) => void;
  onDismissWarning?: (index: number) => void;
  collapsible?: boolean;
}

export function FormValidationSummary({
  title = 'Form Validation',
  errors,
  warnings,
  onDismissError,
  onDismissWarning,
  collapsible = true,
}: FormSummaryProps) {
  const [isExpanded, setIsExpanded] = useState(
    !collapsible || errors.length > 0
  );

  const hasIssues = errors.length > 0 || warnings.length > 0;

  if (!hasIssues) return null;

  const content = (
    <Stack spacing={2}>
      {/* Errors */}
      {errors.length > 0 && (
        <Alert severity="error" variant="outlined">
          <AlertTitle>
            {errors.length} Error{errors.length > 1 ? 's' : ''} Found
          </AlertTitle>
          <Stack spacing={1} sx={{ mt: 1 }}>
            {errors.map((error, index) => (
              <Box
                key={index}
                sx={{ display: 'flex', alignItems: 'flex-start', gap: 1 }}
              >
                <Typography variant="body2" sx={{ flexGrow: 1 }}>
                  • {error}
                </Typography>
                {onDismissError && (
                  <IconButton
                    size="small"
                    onClick={() => onDismissError(index)}
                    aria-label="Dismiss error"
                  >
                    <CloseIcon fontSize="small" />
                  </IconButton>
                )}
              </Box>
            ))}
          </Stack>
        </Alert>
      )}

      {/* Warnings */}
      {warnings.length > 0 && (
        <Alert severity="warning" variant="outlined">
          <AlertTitle>
            {warnings.length} Warning{warnings.length > 1 ? 's' : ''}
          </AlertTitle>
          <Stack spacing={1} sx={{ mt: 1 }}>
            {warnings.map((warning, index) => (
              <Box
                key={index}
                sx={{ display: 'flex', alignItems: 'flex-start', gap: 1 }}
              >
                <Typography variant="body2" sx={{ flexGrow: 1 }}>
                  • {warning}
                </Typography>
                {onDismissWarning && (
                  <IconButton
                    size="small"
                    onClick={() => onDismissWarning(index)}
                    aria-label="Dismiss warning"
                  >
                    <CloseIcon fontSize="small" />
                  </IconButton>
                )}
              </Box>
            ))}
          </Stack>
        </Alert>
      )}
    </Stack>
  );

  if (!collapsible) {
    return content;
  }

  return (
    <Paper variant="outlined" sx={{ borderRadius: 2 }}>
      <Box
        onClick={() => setIsExpanded(!isExpanded)}
        sx={{
          p: 2,
          cursor: 'pointer',
          borderRadius: 2,
          '&:hover': {
            backgroundColor: 'action.hover',
          },
        }}
      >
        <Stack direction="row" alignItems="center" spacing={2}>
          <Typography variant="subtitle2" sx={{ flexGrow: 1 }}>
            {title}
          </Typography>
          <Stack direction="row" spacing={1}>
            {errors.length > 0 && (
              <Chip
                label={errors.length}
                size="small"
                color="error"
                variant="outlined"
              />
            )}
            {warnings.length > 0 && (
              <Chip
                label={warnings.length}
                size="small"
                color="warning"
                variant="outlined"
              />
            )}
          </Stack>
        </Stack>
      </Box>

      <Collapse in={isExpanded}>
        <Box sx={{ p: 2, pt: 0 }}>{content}</Box>
      </Collapse>
    </Paper>
  );
}

export default {
  FieldFeedback: FormFieldFeedback,
  SectionProgress: FormSectionProgress,
  PasswordStrength: PasswordStrengthIndicator,
  ValidationSummary: FormValidationSummary,
};
