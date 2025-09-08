import { Alert, Box, Divider, Paper, Stack, Typography } from '@mui/material';
import { useCallback, useEffect, useRef, useState } from 'react';

// Components
import RegionSelector from '../components/common/RegionSelector';
import { IndicatorManager } from '../components/indicators';
import { ResultsMapViewer } from '../components/results';
import { TasksManager } from '../components/tasks';

// Toast System
import { useCommonToasts } from '../hooks/useCommonToasts';

// Types
import type { GeographicExtent } from '@/types/geographic';

const ApiDemo = () => {
  const toasts = useCommonToasts();

  // State declarations first
  const [geographicExtent, setGeographicExtent] =
    useState<GeographicExtent | null>(null);

  // Function to add tasks to the TasksManager
  const [addTaskFunction, setAddTaskFunction] = useState<
    ((indicatorId: string, place: string) => void) | null
  >(null);
  const addTaskFnRef = useRef<
    ((indicatorId: string, place: string) => void) | null
  >(null);

  // Create stable references to avoid infinite loops in RegionSelector
  const toastsRef = useRef(toasts);
  const setGeographicExtentRef = useRef(setGeographicExtent);

  // Update refs when values change
  useEffect(() => {
    toastsRef.current = toasts;
    setGeographicExtentRef.current = setGeographicExtent;
  }, [toasts, setGeographicExtent]);

  return (
    <Box>
      {/* Region Selector Demo */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Select a region
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <RegionSelector
          onChange={useCallback((region: GeographicExtent) => {
            toastsRef.current.showSuccess(
              `Region selected: ${region.description || region.place || 'Custom area'}`
            );
            setGeographicExtentRef.current(region);
          }, [])}
        />

        {/* Display current geographic extent */}
        {geographicExtent && (
          <Alert severity="info" sx={{ mt: 2 }}>
            <strong>Current Region:</strong>{' '}
            {geographicExtent.description ||
              (geographicExtent.place
                ? `Place: ${geographicExtent.place}`
                : geographicExtent.bounds
                  ? `Bounds: [${geographicExtent.bounds.join(', ')}]`
                  : 'Custom geometry')}
            {geographicExtent.crs && ` (CRS: ${geographicExtent.crs})`}
          </Alert>
        )}
      </Paper>

      {/* Multi-Indicator Management System */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Stack direction="row" alignItems="center" mb={1}>
          <Typography variant="h5" component="h2" sx={{ fontWeight: 600 }}>
            Indicators
          </Typography>
        </Stack>
        <Divider sx={{ mb: 2 }} />
        <IndicatorManager
          geographicExtent={geographicExtent}
          onAddTask={(indicatorId: string, place: string) => {
            if (addTaskFunction) {
              addTaskFunction(indicatorId, place);
            }
          }}
        />
      </Paper>

      {/* Tasks Section */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Tasks
        </Typography>
        <Divider sx={{ mb: 2 }} />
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
        />
      </Paper>

      {/* Results Map Section */}
      <Paper sx={{ m: 0, mb: 3, p: 3 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Results
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <ResultsMapViewer
          baseApiUrl="/api/v1"
          height={600}
          showControls={true}
          showLegend={true}
        />
      </Paper>
    </Box>
  );
};

export default ApiDemo;
