import { useEffect, useState, useCallback } from 'react';
import { Box, Typography, Paper, Chip, Button } from '@mui/material';
import { eventSourceManager } from '../../lib/eventSourceManager';

interface SSEEvent {
  type: string;
  data: string;
  id?: string;
  timestamp: Date;
}

export default function SSEDebugger() {
  const [events, setEvents] = useState<SSEEvent[]>([]);
  const [connectionState, setConnectionState] = useState<'connecting' | 'connected' | 'error' | 'disconnected'>('disconnected');
  const [isConnecting, setIsConnecting] = useState(false);

  const connectToSSE = useCallback(async () => {
    if (isConnecting) return;

    console.log('🔌 SSE DEBUGGER: Starting connection...');
    setIsConnecting(true);
    setConnectionState('connecting');

    try {
      // Use EventSourceManager to connect to all jobs
      console.log('🔌 SSE DEBUGGER: Calling eventSourceManager.connect([])...');
      await eventSourceManager.connect([]);
      console.log('🔌 SSE DEBUGGER: eventSourceManager.connect() completed');
      
      // Subscribe to connection state changes
      console.log('🔌 SSE DEBUGGER: Setting up connection state handler...');
      eventSourceManager.onConnectionChange((state, error) => {
        console.log('🔌 SSE DEBUGGER: Connection state changed to:', state, error);
        setConnectionState(state);
        setIsConnecting(false);
        if (error) {
          console.error('🔌 SSE DEBUGGER: Connection error:', error);
        }
      });

      // Subscribe to job events
      console.log('🔌 SSE DEBUGGER: Setting up event handler...');
      eventSourceManager.subscribe((event) => {
        console.log('📨 SSE DEBUGGER: MESSAGE RECEIVED!');
        console.log('📨 Event data:', event);

        const sseEvent: SSEEvent = {
          type: event.eventType,
          data: JSON.stringify(event.data),
          id: event.jobId,
          timestamp: event.timestamp
        };

        // Add to local state for UI display
        setEvents(prev => [sseEvent, ...prev.slice(0, 49)]); // Keep last 50 events
      });

      console.log('🔌 SSE DEBUGGER: All handlers set up successfully');

    } catch (error) {
      console.error('🔌 SSE DEBUGGER: Failed to connect:', error);
      setConnectionState('error');
      setIsConnecting(false);
    }
  }, [isConnecting]);

  const disconnectFromSSE = useCallback(() => {
    console.log('🔌 SSE DEBUGGER: Manually disconnecting');
    eventSourceManager.disconnect();
    setConnectionState('disconnected');
  }, []);

  const clearEvents = useCallback(() => {
    setEvents([]);
  }, []);

  useEffect(() => {
    // Auto-connect on mount
    connectToSSE();

    // Cleanup on unmount
    return () => {
      eventSourceManager.disconnect();
    };
  }, [connectToSSE]); // Include connectToSSE in dependencies

  const getConnectionColor = () => {
    switch (connectionState) {
      case 'connected': return 'success';
      case 'connecting': return 'warning';
      case 'error': return 'error';
      default: return 'default';
    }
  };

  const getConnectionText = () => {
    switch (connectionState) {
      case 'connected': return 'Connected';
      case 'connecting': return 'Connecting...';
      case 'error': return 'Error';
      default: return 'Disconnected';
    }
  };

  return (
    <Paper sx={{ p: 3, mt: 4 }}>
      <Box sx={{ display: 'flex', alignItems: 'center', gap: 2, mb: 2 }}>
        <Typography variant="h6" component="h2">
          SSE Debugger
        </Typography>
        <Chip 
          label={getConnectionText()} 
          color={getConnectionColor() as 'success' | 'warning' | 'error' | 'default'}
          size="small"
        />
        <Typography variant="caption" color="text.secondary">
          Events: {events.length}
        </Typography>
      </Box>

      <Box sx={{ display: 'flex', gap: 1, mb: 2 }}>
        <Button 
          variant="outlined" 
          size="small"
          onClick={connectToSSE}
          disabled={isConnecting || connectionState === 'connected'}
        >
          Connect
        </Button>
        <Button 
          variant="outlined" 
          size="small"
          onClick={disconnectFromSSE}
          disabled={connectionState === 'disconnected'}
        >
          Disconnect
        </Button>
        <Button 
          variant="outlined" 
          size="small"
          onClick={clearEvents}
          disabled={events.length === 0}
        >
          Clear Events
        </Button>
      </Box>

      <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
        This component connects to the SSE stream using native EventSource API and logs all events to console.
        Check browser console for detailed event information.
      </Typography>

      {events.length > 0 && (
        <Box sx={{ maxHeight: 300, overflow: 'auto' }}>
          <Typography variant="subtitle2" sx={{ mb: 1 }}>
            Recent Events (Last 50):
          </Typography>
          {events.map((event, index) => (
            <Box key={index} sx={{ mb: 1, p: 1}}>
              <Typography variant="caption" component="div" color="text.secondary">
                {event.timestamp.toLocaleTimeString()} - {event.type}
              </Typography>
              <Typography variant="body2" fontFamily="monospace" fontSize="0.8rem">
                {event.data.length > 100 ? `${event.data.substring(0, 100)}...` : event.data}
              </Typography>
            </Box>
          ))}
        </Box>
      )}

      {events.length === 0 && (
        <Typography variant="body2" color="text.secondary" sx={{ fontStyle: 'italic' }}>
          No events received yet. Check console for connection status.
        </Typography>
      )}
    </Paper>
  );
}
