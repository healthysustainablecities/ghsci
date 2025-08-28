import { Box, Typography, Paper, Stack } from '@mui/material';
import { RasterMap } from '../mapping';

interface ResultsViewerProps {
  jobId?: string;
  results?: Array<{
    id: string;
    name: string;
    type: 'raster' | 'vector' | 'table';
    url: string;
    metadata?: Record<string, unknown>;
  }>;
}

export default function ResultsViewer({ jobId, results = [] }: ResultsViewerProps) {
  if (!jobId && results.length === 0) {
    return (
      <Paper sx={{ p: 3, textAlign: 'center' }}>
        <Typography variant="h6" gutterBottom>
          Results Viewer
        </Typography>
        <Typography color="text.secondary">
          Select a completed task to view its results, or browse available results below.
        </Typography>
      </Paper>
    );
  }

  return (
    <Stack spacing={3}>
      <Typography variant="h5" gutterBottom>
        Computation Results
      </Typography>
      
      {jobId && (
        <Paper sx={{ p: 2, bgcolor: 'primary.50' }}>
          <Typography variant="subtitle1">
            Viewing results for task: {jobId}
          </Typography>
        </Paper>
      )}

      {results.length === 0 ? (
        <Paper sx={{ p: 3, textAlign: 'center' }}>
          <Typography color="text.secondary">
            No results available for this task.
          </Typography>
        </Paper>
      ) : (
        results.map((result) => (
          <Paper key={result.id} sx={{ p: 3 }}>
            <Stack spacing={2}>
              <Box>
                <Typography variant="h6" gutterBottom>
                  {result.name}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Type: {result.type} | ID: {result.id}
                </Typography>
                {result.metadata && (
                  <Typography variant="caption" color="text.secondary">
                    {JSON.stringify(result.metadata, null, 2)}
                  </Typography>
                )}
              </Box>
              
              {result.type === 'raster' && (
                <RasterMap
                  rasterUrl={result.url}
                  height={400}
                  legend={{
                    mode: 'continuous',
                    continuous: {
                      title: result.name,
                      orientation: 'horizontal',
                      dense: true
                    }
                  }}
                />
              )}
              
              {result.type === 'vector' && (
                <Box sx={{ height: 400, display: 'flex', alignItems: 'center', justifyContent: 'center', bgcolor: 'grey.100', borderRadius: 1 }}>
                  <Typography color="text.secondary">
                    Vector visualization component will be implemented here
                  </Typography>
                </Box>
              )}
              
              {result.type === 'table' && (
                <Box sx={{ height: 400, display: 'flex', alignItems: 'center', justifyContent: 'center', bgcolor: 'grey.100', borderRadius: 1 }}>
                  <Typography color="text.secondary">
                    Table visualization component will be implemented here
                  </Typography>
                </Box>
              )}
            </Stack>
          </Paper>
        ))
      )}
    </Stack>
  );
}
