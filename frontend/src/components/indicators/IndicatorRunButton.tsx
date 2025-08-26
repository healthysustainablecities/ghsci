import React, { useState, useCallback } from 'react';
import {
  Button,
  Dialog,
  DialogTitle,
  DialogContent,
  DialogActions,
  TextField,
  Box,
  Typography,
  Alert,
  CircularProgress,
} from '@mui/material';
import {
  PlayArrow as PlayArrowIcon,
  Settings as SettingsIcon,
} from '@mui/icons-material';
import { useCommonToasts } from '../../hooks/useCommonToasts';
import { useGlobalJobStream } from '../../hooks/useWebSocket';
import type { IndicatorSchema } from '../../generated/api';

interface IndicatorRunButtonProps {
  indicator: IndicatorSchema;
  onJobCreated?: (jobId: string) => void;
}

export default function IndicatorRunButton({ indicator, onJobCreated }: IndicatorRunButtonProps) {
  const [isOpen, setIsOpen] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const [parameters, setParameters] = useState<Record<string, any>>({});
  const [layers, setLayers] = useState<Record<string, any>>({});
  
  const toasts = useCommonToasts();
  const { data: wsData } = useGlobalJobStream();

  const handleRun = useCallback(async () => {
    if (!indicator) return;

    setIsRunning(true);
    
    try {
      const baseUrl = import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000/api/v1';
      
      // Create a simple request payload
      const requestPayload = {
        parameters: parameters,
        layers: layers,
      };

      const response = await fetch(`${baseUrl}/indicators/${indicator.id}/run`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify(requestPayload),
      });

      if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
      }

      const result = await response.json();
      
      if (result.jobId) {
        toasts.showSuccess(`Job ${result.jobId} started successfully!`);
        onJobCreated?.(result.jobId);
        setIsOpen(false);
        
        // Reset form
        setParameters({});
        setLayers({});
      } else {
        throw new Error('No job ID returned from server');
      }
      
    } catch (error) {
      console.error('Failed to run indicator:', error);
      toasts.showError(`Failed to run indicator: ${error instanceof Error ? error.message : 'Unknown error'}`);
    } finally {
      setIsRunning(false);
    }
  }, [indicator, parameters, layers, toasts, onJobCreated]);

  const handleOpen = () => setIsOpen(true);
  const handleClose = () => setIsOpen(false);

  // Check if this indicator has a running job
  const runningJob = wsData?.jobs?.find(
    job => job.indicator_id === indicator.id && 
    ['queued', 'running'].includes(job.status)
  );

  return (
    <>
      <Button
        variant="contained"
        color="primary"
        startIcon={runningJob ? <CircularProgress size={16} /> : <PlayArrowIcon />}
        onClick={handleOpen}
        disabled={isRunning}
        sx={{ minWidth: 120 }}
      >
        {runningJob ? `Running (${Math.round((runningJob.progress || 0) * 100)}%)` : 'Run'}
      </Button>

      <Dialog open={isOpen} onClose={handleClose} maxWidth="md" fullWidth>
        <DialogTitle>
          <Box display="flex" alignItems="center" gap={1}>
            <SettingsIcon />
            Run {indicator.name}
          </Box>
        </DialogTitle>
        
        <DialogContent>
          <Box sx={{ mt: 2 }}>
            <Typography variant="h6" gutterBottom>
              Parameters
            </Typography>
            <TextField
              fullWidth
              multiline
              rows={4}
              label="Parameters (JSON)"
              value={JSON.stringify(parameters, null, 2)}
              onChange={(e) => {
                try {
                  const parsed = JSON.parse(e.target.value);
                  setParameters(parsed);
                } catch {
                  // Invalid JSON, keep current value
                }
              }}
              placeholder='{"param1": "value1", "param2": "value2"}'
              sx={{ mb: 2 }}
            />

            <Typography variant="h6" gutterBottom>
              Layers
            </Typography>
            <TextField
              fullWidth
              multiline
              rows={4}
              label="Layers (JSON)"
              value={JSON.stringify(layers, null, 2)}
              onChange={(e) => {
                try {
                  const parsed = JSON.parse(e.target.value);
                  setLayers(parsed);
                } catch {
                  // Invalid JSON, keep current value
                }
              }}
              placeholder='{"layer1": {"source_type": "file", "path": "/path/to/file"}}'
            />

            {runningJob && (
              <Alert severity="info" sx={{ mt: 2 }}>
                Job {runningJob.id} is currently running with {Math.round((runningJob.progress || 0) * 100)}% progress
              </Alert>
            )}
          </Box>
        </DialogContent>

        <DialogActions>
          <Button onClick={handleClose} disabled={isRunning}>
            Cancel
          </Button>
          <Button
            onClick={handleRun}
            variant="contained"
            disabled={isRunning}
            startIcon={isRunning ? <CircularProgress size={16} /> : <PlayArrowIcon />}
          >
            {isRunning ? 'Starting...' : 'Run Indicator'}
          </Button>
        </DialogActions>
      </Dialog>
    </>
  );
}
