/**
 * Status Helper Utilities
 *
 * Consolidated status logic to eliminate duplication across components
 */

import {
    Cancel as CancelIcon,
    CheckCircle as CheckCircleIcon,
    CheckCircle as ConnectedIcon,
    HourglassEmpty as ConnectingIcon,
    Cancel as DisconnectedIcon,
    Error as ErrorIcon,
    PlayArrow as PlayArrowIcon,
    Schedule as ScheduleIcon,
} from '@mui/icons-material';
import React from 'react';

// Type definitions
export type TaskStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'error' | 'pending';
export type ConnectionStatus = 'connected' | 'connecting' | 'disconnected' | 'error';

export type StatusColor = 'default' | 'primary' | 'secondary' | 'error' | 'warning' | 'info' | 'success';

export interface StatusConfig {
  icon: React.ReactElement;
  color: StatusColor;
  label: string;
}

// Task status configuration
const TASK_STATUS_CONFIG: Record<TaskStatus, StatusConfig> = {
  queued: {
    icon: <ScheduleIcon />,
    color: 'warning',
    label: 'Queued',
  },
  running: {
    icon: <PlayArrowIcon />,
    color: 'primary',
    label: 'Running',
  },
  completed: {
    icon: <CheckCircleIcon />,
    color: 'success',
    label: 'Completed',
  },
  failed: {
    icon: <ErrorIcon />,
    color: 'error',
    label: 'Failed',
  },
  cancelled: {
    icon: <CancelIcon />,
    color: 'default',
    label: 'Cancelled',
  },
  error: {
    icon: <ErrorIcon />,
    color: 'error',
    label: 'Error',
  },
  pending: {
    icon: <ScheduleIcon />,
    color: 'warning',
    label: 'Pending',
  },
};

// Connection status configuration
const CONNECTION_STATUS_CONFIG: Record<ConnectionStatus, StatusConfig> = {
  connected: {
    icon: <ConnectedIcon fontSize="small" />,
    color: 'success',
    label: 'Connected',
  },
  connecting: {
    icon: <ConnectingIcon fontSize="small" />,
    color: 'warning',
    label: 'Connecting',
  },
  disconnected: {
    icon: <DisconnectedIcon fontSize="small" />,
    color: 'default',
    label: 'Disconnected',
  },
  error: {
    icon: <ErrorIcon fontSize="small" />,
    color: 'error',
    label: 'Error',
  },
};

/**
 * Get status configuration for a given status and type
 */
export function getStatusConfig(
  status: string,
  type: 'task' | 'connection' = 'task'
): StatusConfig {
  const normalizedStatus = status.toLowerCase() as TaskStatus | ConnectionStatus;

  if (type === 'connection') {
    return CONNECTION_STATUS_CONFIG[normalizedStatus as ConnectionStatus] || CONNECTION_STATUS_CONFIG.disconnected;
  }

  return TASK_STATUS_CONFIG[normalizedStatus as TaskStatus] || TASK_STATUS_CONFIG.queued;
}

/**
 * Get status icon for a given status and type
 */
export function getStatusIcon(
  status: string,
  type: 'task' | 'connection' = 'task'
): React.ReactElement {
  return getStatusConfig(status, type).icon;
}

/**
 * Get status color for a given status and type
 */
export function getStatusColor(
  status: string,
  type: 'task' | 'connection' = 'task'
): StatusColor {
  return getStatusConfig(status, type).color;
}

/**
 * Get status label for a given status and type
 */
export function getStatusLabel(
  status: string,
  type: 'task' | 'connection' = 'task'
): string {
  return getStatusConfig(status, type).label;
}
