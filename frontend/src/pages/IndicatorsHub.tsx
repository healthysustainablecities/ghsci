import { Box, CircularProgress, Divider, Paper, Stack, Typography } from '@mui/material';
import { lazy, Suspense, useCallback, useRef, useState } from 'react';

// Lazy load heavy components
const IndicatorManager = lazy(() => import('../components/indicators').then(m => ({ default: m.IndicatorManager })));
const TasksManager = lazy(() => import('../components/tasks').then(m => ({ default: m.TasksManager })));

const IndicatorsHub = () => {
  // Function to add tasks to the TasksManager
  const [addTaskFunction, setAddTaskFunction] = useState<
    ((indicatorId: string, place: string) => void) | null
  >(null);
  const addTaskFnRef = useRef<
    ((indicatorId: string, place: string) => void) | null
  >(null);

  // Lift selected task state to parent
  const [setSelectedJobId] = useState<string | null>(null);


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


        <Suspense fallback={
            <Box sx={{ display: 'flex', justifyContent: 'center', p: 3 }}>
            <CircularProgress size={28} />
            </Box>
        }>
          <IndicatorManager
            onAddTask={(indicatorId: string, place: string) => {
              if (addTaskFunction) {
                addTaskFunction(indicatorId, place);
              }
            }}
          />
        </Suspense>

      </Paper>

      {/* Tasks Section */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Tasks
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <Suspense fallback={
            <Box sx={{ display: 'flex', justifyContent: 'center', p: 3 }}>
            <CircularProgress size={28} />
            </Box>
        }>
          <TasksManager
            onAddTask={useCallback(
              (addTaskFn: (indicatorId: string, place: string) => void) => {
                // Update only if identity changed to avoid extra renders
                if (addTaskFnRef.current !== addTaskFn) {
                  addTaskFnRef.current = addTaskFn;
                  setAddTaskFunction(() => addTaskFn);
                }
              },
              []
            )}
            onJobSelect={setSelectedJobId}
          />
        </Suspense>
      </Paper>

    </Box>
  );
};

export default IndicatorsHub;
