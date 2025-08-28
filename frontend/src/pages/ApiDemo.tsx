import { useState, useCallback, useRef, useEffect } from 'react';
import {
  Box,
  Typography,
  Paper,
  Alert,
  Divider,
} from '@mui/material';

// API Hooks - Now using Orval generated hooks
import {
  useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet,
} from '../generated/api';
import type { IndicatorSchema } from '../generated/api';

// Components
import RunIndicatorDialog from '../components/common/RunIndicatorDialog';
import RegionSelector from '../components/common/RegionSelector';
import { IndicatorManager } from '../components/indicators';
import { TasksManager } from '../components/tasks';
import { ResultsMap } from '../components/results';
// import SSEDebugger from '../components/common/SSEDebugger';

// Toast System
import { useCommonToasts } from '../hooks/useCommonToasts';



// Types
import type { GeographicExtent } from '@/types/geographic';

const ApiDemo = () => {
  const toasts = useCommonToasts();




  // State declarations first
  const [selectedIndicator, setSelectedIndicator] = useState<IndicatorSchema | null>(null);
  const [runDialogOpen, setRunDialogOpen] = useState(false);
  const [geographicExtent, setGeographicExtent] = useState<GeographicExtent | null>(null);
  
  // Function to add tasks to the TasksManager
  const [addTaskFunction, setAddTaskFunction] = useState<((indicatorId: string, place: string) => void) | null>(null);

  // Create stable references to avoid infinite loops in RegionSelector
  const toastsRef = useRef(toasts);
  const setGeographicExtentRef = useRef(setGeographicExtent);

  // Update refs when values change
  useEffect(() => {
    toastsRef.current = toasts;
    setGeographicExtentRef.current = setGeographicExtent;
  }, [toasts, setGeographicExtent]);



  // Get schema for selected indicator
  const selectedIndicatorSchema = useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet(
    selectedIndicator?.id || ''
  );

 
  // Handle closing run dialog
  const handleCloseRunDialog = () => {
    setRunDialogOpen(false);
    setSelectedIndicator(null);
  };

  // Handle running indicator with parameters (used by RunIndicatorDialog)
  const handleRunIndicator = (parameters: Record<string, unknown>) => {
    if (!selectedIndicator) return;

    // Extract geographical parameters
    const geographicalParams = ['place', 'bounds', 'geometry', 'crs'];
    const geographicalParameters: Record<string, unknown> = {};

    // Extract geographical parameters
    Object.entries(parameters).forEach(([key, value]) => {
      if (geographicalParams.includes(key)) {
        geographicalParameters[key] = value;
      }
    });

    // Validate bounds format if present
    if (geographicalParameters.bounds) {
      const bounds = geographicalParameters.bounds;
      if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every(b => typeof b === 'number')) {
        alert('Bounds must be an array of 4 numbers: [minLon, minLat, maxLon, maxLat]');
        return;
      }
    }

    // Validate CRS format if present
    if (geographicalParameters.crs && typeof geographicalParameters.crs === 'string') {
      if (!geographicalParameters.crs.startsWith('EPSG:')) {
        alert('CRS must start with "EPSG:" (e.g., "EPSG:4326")');
        return;
      }
    }



    toasts.showInfo('Running indicator with provided parameters...');

    // Run the indicator via the addTaskFunction callback
    if (addTaskFunction) {
      const place = geographicalParameters.place as string || 'Alessandria';
      addTaskFunction(selectedIndicator.id, place);
    }

    // Close the dialog
    handleCloseRunDialog();
  };



  return (
    <Box sx={{ py: 4 }}>
     
    {/* Region Selector Demo */}
      <Paper sx={{ p: 3, mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Select a region
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <RegionSelector onChange={useCallback((region: GeographicExtent) => {
            toastsRef.current.showSuccess(`Region selected: ${region.description || region.place || 'Custom area'}`);
            setGeographicExtentRef.current(region);
        }, [])} />
        
        {/* Display current geographic extent */}
        {geographicExtent && (
          <Alert severity="info" sx={{ mt: 2 }}>
            <strong>Current Region:</strong> {geographicExtent.description || 
              (geographicExtent.place ? `Place: ${geographicExtent.place}` : 
               geographicExtent.bounds ? `Bounds: [${geographicExtent.bounds.join(', ')}]` : 
               'Custom geometry')}
            {geographicExtent.crs && ` (CRS: ${geographicExtent.crs})`}
          </Alert>
        )}
      </Paper>

      {/* Multi-Indicator Management System */}
      <Paper sx={{ p: 3, mb: 4 }}>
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
      <Paper sx={{ p: 3, mb: 4 }}>
        <TasksManager onAddTask={useCallback((addTaskFn: (indicatorId: string, place: string) => void) => {
          setAddTaskFunction(() => addTaskFn);
        }, [])} />


      </Paper>

      {/* Results Map Section */}
      <Paper sx={{ p: 3, mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          Results
        </Typography>
        <Divider sx={{ mb: 2 }} />
        <Typography variant="body2" color="text.secondary" sx={{ mb: 3 }}>
          View and interact with computed indicator results on an interactive map. 
          Use the sidebar to control layer visibility and global map settings.
        </Typography>
        <ResultsMap height={600} />
      </Paper>

      {/* Run Indicator Dialog */}
      <RunIndicatorDialog
        open={runDialogOpen}
        indicator={selectedIndicatorSchema.data || null}
        onClose={handleCloseRunDialog}
        onRun={handleRunIndicator}
        loading={selectedIndicatorSchema.isLoading}
      />

      {/* SSE Debugger Component
      <SSEDebugger /> */}

    </Box>
  );
};

export default ApiDemo;
