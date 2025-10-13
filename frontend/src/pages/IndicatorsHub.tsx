import { Alert, Box, Divider, Paper, Stack, Typography } from '@mui/material';
import { lazy, Suspense, useCallback, useRef, useState } from 'react';

// Lazy load heavy components
const IndicatorManager = lazy(() => import('../components/indicators').then(m => ({ default: m.IndicatorManager })));
const ResultsMapViewer = lazy(() => import('../components/results').then(m => ({ default: m.ResultsMapViewer })));
const TasksManager = lazy(() => import('../components/tasks').then(m => ({ default: m.TasksManager })));

const IndicatorsHub = () => {
  // Function to add tasks to the TasksManager
  const [addTaskFunction, setAddTaskFunction] = useState<
    ((indicatorId: string, place: string) => void) | null
  >(null);
  const addTaskFnRef = useRef<
    ((indicatorId: string, place: string) => void) | null
  >(null);

  // Lift selected job state to parent
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);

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
        <Suspense fallback={<Alert severity="info">Loading indicators...</Alert>}>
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
        <Suspense fallback={<Alert severity="info">Loading tasks...</Alert>}>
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

      {/* Results Map Section */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Results
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <Suspense fallback={<Alert severity="info">Loading map viewer...</Alert>}>
          <ResultsMapViewer
            baseApiUrl="http://localhost:8000/api/v1"
            jobId={selectedJobId}
            height={600}
            showControls={true}
            showLegend={true}
          />
        </Suspense>
      </Paper>
    </Box>
  );
};

export default IndicatorsHub;
