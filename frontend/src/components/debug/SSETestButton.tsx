/**
 * Debug component to test SSE connection by creating a test task
 * Only renders in development mode
 */

import { PlayArrow as PlayIcon } from '@mui/icons-material';
import { Button, CircularProgress, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import { useRunIndicatorApiV1IndicatorsIndicatorIdRunPost } from '../../generated/api';

export function SSETestButton() {
  const [isRunning, setIsRunning] = useState(false);
  const runIndicatorMutation = useRunIndicatorApiV1IndicatorsIndicatorIdRunPost();

  const handleTestSSE = async () => {
    if (isRunning) return;

    setIsRunning(true);

    try {
      if (import.meta.env.DEV) {
        console.log('🧪 SSETestButton: Creating test task...');
        console.log('🧪 SSETestButton: Watch console for SSE events after task creation');
      }

      // Create a simple test task
      const response = await runIndicatorMutation.mutateAsync({
        indicatorId: 'population_per_sqkm',
        data: {
          parameters: {},
          layers: {
            population: {
              source_type: 'file',
              path: 'data/population/GHS_POP_E2020_GLOBE_R2022A_54009_100_V1_0_R6_C17.tif',
            },
          },
        },
      });

      if (import.meta.env.DEV) {
        console.log('🧪 SSETestButton: Test task created:', response);
        console.log('🧪 SSETestButton: Task ID:', response.jobId);
        console.log('🧪 SSETestButton: Watch for SSE events in the event logger above');
      }
    } catch (error) {
      console.error('🧪 SSETestButton: Failed to create test task:', error);
    } finally {
      setIsRunning(false);
    }
  };

  // Only show in development
  if (!import.meta.env.DEV) {
    return null;
  }

  return (
    <Stack spacing={1}>
      <Typography variant="caption" color="text.secondary" fontWeight="bold">SSE Test</Typography>

      <Button
        variant="outlined"
        size="small"
        startIcon={isRunning ? <CircularProgress size={16} /> : <PlayIcon />}
        onClick={handleTestSSE}
        disabled={isRunning}
        sx={{ alignSelf: 'flex-start' }}
      >
        {isRunning ? 'Creating Test Task...' : 'Create Test Task'}
      </Button>
    </Stack>
  );
}
