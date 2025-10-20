/**
 * Debug component to monitor SSE connection status
 *
 * Shows real-time connection state and event statistics
 * Only renders in development mode
 */

import { Alert, Chip, Paper, Stack, Typography } from '@mui/material';
import { useEffect, useState } from 'react';
import { FEATURES } from '../../config/features';
import type { ConnectionState } from '../../lib/sseClient';
import { sseClient } from '../../lib/sseClient';
import { getStatusColor, getStatusIcon } from '../../utils/statusHelpers';

export function SSEConnectionStatus() {
  const [connectionState, setConnectionState] = useState<ConnectionState>('disconnected');
  const [error, setError] = useState<Error | null>(null);
  const [eventCount, setEventCount] = useState(0);
  const [connectionStartTime, setConnectionStartTime] = useState<Date | null>(null);
  const [connectionDuration, setConnectionDuration] = useState<number>(0);

  useEffect(() => {
    // Subscribe to connection state changes
    const unsubscribe = sseClient.onStateChange((state, err) => {
      setConnectionState(state);
      setError(err || null);

      if (state === 'connecting') {
        setConnectionStartTime(new Date());
      } else if (state === 'connected' || state === 'error' || state === 'disconnected') {
        setConnectionStartTime(null);
      }
    });

    // Subscribe to events to count them
    const unsubscribeEvents = sseClient.subscribe(() => {
      setEventCount(count => count + 1);
    });

    return () => {
      unsubscribe();
      unsubscribeEvents();
    };
  }, []);

  // Update connection duration while connecting
  useEffect(() => {
    if (!connectionStartTime) {
      setConnectionDuration(0);
      return;
    }

    const interval = setInterval(() => {
      setConnectionDuration(Math.round((Date.now() - connectionStartTime.getTime()) / 1000));
    }, 100);

    return () => clearInterval(interval);
  }, [connectionStartTime]);

  // Only show if debug monitors are enabled
  if (!FEATURES.DEBUG_MONITORS) {
    return null;
  }

  // Status helpers now imported from utilities

  return (
    <Paper
      sx={{
        p: 2,
        mb: 2,
        backgroundColor: 'background.default',
        border: '1px dashed',
        borderColor: 'divider',
      }}
    >
      <Stack spacing={1}>
        <Typography variant="caption" color="text.secondary" fontWeight="bold">
          SSE Connection Status (DEV)
        </Typography>

        <Stack direction="row" spacing={2} alignItems="center">
          <Chip
            icon={getStatusIcon(connectionState, 'connection')}
            label={connectionState.toUpperCase()}
            color={getStatusColor(connectionState, 'connection')}
            size="small"
          />

          <Typography variant="caption" color="text.secondary">
            Events received: {eventCount}
          </Typography>

          {connectionState === 'connecting' && connectionDuration > 0 && (
            <Typography variant="caption" color="warning.main">
              Connecting... {connectionDuration}s
            </Typography>
          )}

          {connectionState === 'connected' && (
            <Typography variant="caption" color="success.main">
              ✓ Connected
            </Typography>
          )}
        </Stack>

        {error && (
          <Alert severity="error" variant="outlined" sx={{ mt: 1 }}>
            <Typography variant="caption">
              {error.message}
            </Typography>
          </Alert>
        )}
      </Stack>
    </Paper>
  );
}
