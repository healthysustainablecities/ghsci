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
  useRunIndicatorApiV1IndicatorsIndicatorIdRunPost 
} from '../generated/api';
import type { IndicatorSchema } from '../generated/api';

// Loading States - not currently used
// import {
//   LoadingSpinner,
//   CardSkeleton,
//   ErrorState,
// } from '../components/common/LoadingStates';

// Components
import RunIndicatorDialog from '../components/common/RunIndicatorDialog';
import RegionSelector from '../components/common/RegionSelector';
import { IndicatorManager } from '../components/indicators';
import { JobMonitoringDashboard } from '../components/jobs';

// Toast System
import { useCommonToasts } from '../hooks/useCommonToasts';

// Job Management
import { useJobManagement } from '../hooks/useJobManagement';



// Types
import type { GeographicExtent } from '@/types/geographic';

const ApiDemo = () => {
  const toasts = useCommonToasts();
  const { clearJobList } = useJobManagement();

  // State declarations first
  const [selectedIndicator, setSelectedIndicator] = useState<IndicatorSchema | null>(null);
  const [runDialogOpen, setRunDialogOpen] = useState(false);
  const [geographicExtent, setGeographicExtent] = useState<GeographicExtent | null>(null);

  // Enhanced clearJobList with toast notification
  const handleClearJobs = useCallback(() => {
    clearJobList();
    toasts.showInfo('All jobs cleared (including running jobs) for new computation batch');
  }, [clearJobList, toasts]);

  // Create stable references to avoid infinite loops in RegionSelector
  const toastsRef = useRef(toasts);
  const setGeographicExtentRef = useRef(setGeographicExtent);

  // Update refs when values change
  useEffect(() => {
    toastsRef.current = toasts;
    setGeographicExtentRef.current = setGeographicExtent;
  }, [toasts, setGeographicExtent]);

  // API Hooks - Now using Orval generated hooks
  // const indicatorsQuery = useIndicators(); // Not currently used
  const runIndicatorMutation = useRunIndicatorApiV1IndicatorsIndicatorIdRunPost();

  // Get schema for selected indicator
  const selectedIndicatorSchema = useGetIndicatorSchemaEndpointApiV1IndicatorsIndicatorIdSchemaGet(
    selectedIndicator?.id || ''
  );

 
  // Handle closing run dialog
  const handleCloseRunDialog = () => {
    setRunDialogOpen(false);
    setSelectedIndicator(null);
  };

  // Handle running indicator with parameters
  const handleRunIndicator = (parameters: Record<string, unknown>) => {
    if (!selectedIndicator) return;

    // Separate geographical parameters from technical parameters
    const geographicalParams = ['place', 'bounds', 'geometry', 'crs'];
    const geographicalParameters: Record<string, unknown> = {};
    const technicalParameters: Record<string, unknown> = {};

    // Extract geographical parameters
    Object.entries(parameters).forEach(([key, value]) => {
      if (geographicalParams.includes(key)) {
        geographicalParameters[key] = value;
      } else {
        technicalParameters[key] = value;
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

    // Create the request payload - simplified for now
    const request = {
      parameters: technicalParameters,
      layers: {} // Empty layers for now, will need proper structure
    };

    toasts.showInfo('Running indicator with provided parameters...');

    // Clear the job list before starting new indicator
    handleClearJobs();

    // Run the indicator
    runIndicatorMutation.mutate({
      indicatorId: selectedIndicator.id,
      data: request
    });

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
            onIndicatorsRunStart={handleClearJobs}
          />
      </Paper>
        
      {/* Jobs Section */}
      <Paper sx={{ p: 3, mb: 4 }}>
        <JobMonitoringDashboard />
      </Paper>

      {/* Run Indicator Dialog */}
      <RunIndicatorDialog
        open={runDialogOpen}
        indicator={selectedIndicatorSchema.data || null}
        onClose={handleCloseRunDialog}
        onRun={handleRunIndicator}
        loading={runIndicatorMutation.isPending || selectedIndicatorSchema.isLoading}
      />

      {/* Mutation Status */}
      {runIndicatorMutation.isSuccess && (
        <Alert severity="success" sx={{ mt: 2 }}>
          ✅ Indicator started successfully! Job ID:{' '}
          {runIndicatorMutation.data?.data?.jobId}
        </Alert>
      )}

      {runIndicatorMutation.isError && (
        <Alert severity="error" sx={{ mt: 2 }}>
          ❌ Failed to start indicator: {runIndicatorMutation.error?.message}
        </Alert>
      )}
    </Box>
  );
};

export default ApiDemo;
