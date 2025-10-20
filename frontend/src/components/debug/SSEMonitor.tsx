/**
 * SSE Connection Monitor Component
 *
 * Provides real-time monitoring of SSE connection state and statistics
 * for debugging geospatial job processing issues.
 */

import {
    CheckCircle as CheckCircleIcon,
    Error as ErrorIcon,
    ExpandMore as ExpandMoreIcon,
    Refresh as RefreshIcon,
    Schedule as ScheduleIcon,
    WifiOff as WifiOffIcon,
} from '@mui/icons-material';
import {
    Accordion,
    AccordionDetails,
    AccordionSummary,
    Box,
    Card,
    CardContent,
    Chip,
    IconButton,
    LinearProgress,
    Paper,
    Table,
    TableBody,
    TableCell,
    TableContainer,
    TableHead,
    TableRow,
    Typography,
} from '@mui/material';
import { useEffect, useState } from 'react';
import { FEATURES } from '../../config/features';
import type { ConnectionState } from '../../lib/sseClient';
import { sseClient } from '../../lib/sseClient';

export function SSEMonitor() {
  // Only render if SSE monitoring is enabled
  if (!FEATURES.SSE_MONITOR) {
    return null;
  }

  const [connectionState, setConnectionState] = useState<ConnectionState>('disconnected');
  const [error, setError] = useState<Error | null>(null);
  const [eventCount, setEventCount] = useState(0);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    // Subscribe to connection state changes
    const unsubscribeState = sseClient.onStateChange((state, err) => {
      setConnectionState(state);
      setError(err || null);
    });

    // Subscribe to events to count them
    const unsubscribeEvents = sseClient.subscribe(() => {
      setEventCount((count) => count + 1);
    });

    return () => {
      unsubscribeState();
      unsubscribeEvents();
    };
  }, []);

  const getConnectionIcon = () => {
    switch (connectionState) {
      case 'connected':
        return <CheckCircleIcon color="success" />;
      case 'connecting':
        return <ScheduleIcon color="warning" />;
      case 'error':
        return <ErrorIcon color="error" />;
      case 'disconnected':
      default:
        return <WifiOffIcon color="disabled" />;
    }
  };

  const getConnectionColor = () => {
    switch (connectionState) {
      case 'connected':
        return 'success';
      case 'connecting':
        return 'warning';
      case 'error':
        return 'error';
      case 'disconnected':
      default:
        return 'default';
    }
  };

  const isConnected = connectionState === 'connected';

  return (
    <Card sx={{ maxWidth: 600, margin: 2 }}>
      <CardContent>
        <Box display="flex" alignItems="center" justifyContent="space-between" mb={2}>
          <Box display="flex" alignItems="center" gap={1}>
            {getConnectionIcon()}
            <Typography variant="h6">SSE Connection Monitor</Typography>
          </Box>
          <Box display="flex" alignItems="center" gap={1}>
            <Chip
              label={connectionState.toUpperCase()}
              color={getConnectionColor()}
              size="small"
            />
            <IconButton
              size="small"
              onClick={() => window.location.reload()}
              title="Refresh"
            >
              <RefreshIcon />
            </IconButton>
          </Box>
        </Box>

        {error && (
          <Box mb={2} p={1} bgcolor="error.light" borderRadius={1}>
            <Typography variant="body2" color="error.contrastText">
              <strong>Error:</strong> {error.message}
            </Typography>
          </Box>
        )}

        <Accordion expanded={expanded} onChange={() => setExpanded(!expanded)}>
          <AccordionSummary expandIcon={<ExpandMoreIcon />}>
            <Typography variant="subtitle2">Connection Statistics</Typography>
          </AccordionSummary>
          <AccordionDetails>
            <TableContainer component={Paper} variant="outlined">
              <Table size="small">
                <TableHead>
                  <TableRow>
                    <TableCell>Metric</TableCell>
                    <TableCell align="right">Value</TableCell>
                  </TableRow>
                </TableHead>
                <TableBody>
                  <TableRow>
                    <TableCell>Connection State</TableCell>
                    <TableCell align="right">
                      <Chip
                        label={connectionState}
                        color={getConnectionColor()}
                        size="small"
                      />
                    </TableCell>
                  </TableRow>
                  <TableRow>
                    <TableCell>Is Connected</TableCell>
                    <TableCell align="right">{isConnected ? 'Yes' : 'No'}</TableCell>
                  </TableRow>
                  <TableRow>
                    <TableCell>Events Received</TableCell>
                    <TableCell align="right">{eventCount}</TableCell>
                  </TableRow>
                </TableBody>
              </Table>
            </TableContainer>
          </AccordionDetails>
        </Accordion>

        {/* Connection Health Indicator */}
        <Box mt={2}>
          <Typography variant="body2" gutterBottom>
            Connection Health
          </Typography>
          <LinearProgress
            variant="determinate"
            value={isConnected ? 100 : 0}
            color={isConnected ? 'success' : 'error'}
            sx={{ height: 8, borderRadius: 4 }}
          />
        </Box>
      </CardContent>
    </Card>
  );
};

export default SSEMonitor;
