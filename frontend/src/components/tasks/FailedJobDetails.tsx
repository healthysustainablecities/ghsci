import {
    Alert,
    Box,
    Paper,
    Stack,
    Typography,
} from '@mui/material';
import React from 'react';
import type { JobResponse } from '../../generated/api';

export interface FailedJobDetailsProps {
  job: JobResponse;
}

export const FailedJobDetails: React.FC<FailedJobDetailsProps> = ({ job }) => {
  if (!job.error) {
    return (
      <Alert severity="info">
        No error details available for this task.
      </Alert>
    );
  }

  return (
    <Stack spacing={2}>
      {/* Error Summary */}
      <Paper sx={{ p: 2 }}>
        <Typography variant="h6" gutterBottom>
          Error Summary
        </Typography>
        <Typography variant="body2" color="error">
          {job.error}
        </Typography>
      </Paper>

      {/* Task Information */}
      <Paper sx={{ p: 2 }}>
        <Typography variant="h6" gutterBottom>
          Task Information
        </Typography>
        <Stack spacing={1}>
          <Typography variant="body2">
            <strong>Task ID:</strong> {job.id}
          </Typography>
          <Typography variant="body2">
            <strong>Status:</strong> {job.status}
          </Typography>
          <Typography variant="body2">
            <strong>Created:</strong> {new Date(job.createdAt).toLocaleString()}
          </Typography>
          {job.startedAt && (
            <Typography variant="body2">
              <strong>Started:</strong> {new Date(job.startedAt).toLocaleString()}
            </Typography>
          )}
          {job.finishedAt && (
            <Typography variant="body2">
              <strong>Finished:</strong> {new Date(job.finishedAt).toLocaleString()}
            </Typography>
          )}
        </Stack>
      </Paper>

      {/* Progress Notes */}
      {job.notes && job.notes.length > 0 && (
        <Paper sx={{ p: 2 }}>
          <Typography variant="h6" gutterBottom>
            Progress Notes
          </Typography>
          <Stack spacing={1}>
            {job.notes.map((note, index) => (
              <Typography key={index} variant="body2" sx={{ fontFamily: 'monospace' }}>
                {note}
              </Typography>
            ))}
          </Stack>
        </Paper>
      )}

      {/* Outputs */}
      {job.outputs && Object.keys(job.outputs).length > 0 && (
        <Paper sx={{ p: 2 }}>
          <Typography variant="h6" gutterBottom>
            Outputs
          </Typography>
          <Stack spacing={1}>
            {Object.entries(job.outputs).map(([key, value]) => (
              <Box key={key}>
                <Typography variant="body2" fontWeight="bold">
                  {key}:
                </Typography>
                <Typography variant="body2" sx={{ fontFamily: 'monospace', ml: 2 }}>
                  {JSON.stringify(value, null, 2)}
                </Typography>
              </Box>
            ))}
          </Stack>
        </Paper>
      )}
    </Stack>
  );
};
