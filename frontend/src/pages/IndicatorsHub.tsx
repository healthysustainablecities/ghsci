import { Box, Divider, Paper, Stack, Typography } from '@mui/material';
import { lazy, useRef, useState } from 'react';
import { LazyComponentWrapper } from '../components/common/LazyComponentWrapper';

// Lazy load heavy components
const IndicatorManager = lazy(() => import('../components/indicators').then(m => ({ default: m.IndicatorManager })));
const TasksManager = lazy(() => import('../components/tasks').then(m => ({ default: m.TasksManager })));

function IndicatorsHub() {
  // Lift selected task state to parent
  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(null);

  // Ref to store the task adder function from TasksManager
  const addTaskRef = useRef<((indicatorId: string, place: string) => void) | null>(null);


  return (
    <Box>
      {/* Multi-Indicator Management System */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Stack direction="row" alignItems="center" mb={1}>
          <Typography variant="h5" component="h2" sx={{ fontWeight: 600 }}>
            Indicators
          </Typography>
        </Stack>
        <Divider sx={{ mb: 2 }} />


        <LazyComponentWrapper>
          <IndicatorManager
            onAddTask={(id, place) => addTaskRef.current?.(id, place)}
          />
        </LazyComponentWrapper>

      </Paper>

      {/* Tasks Section */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Tasks
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <LazyComponentWrapper>
          <TasksManager
            onAddTask={(fn) => { addTaskRef.current = fn; }}
            onTaskSelect={setSelectedTaskId}
          />
        </LazyComponentWrapper>
      </Paper>

    </Box>
  );
};

export default IndicatorsHub;
