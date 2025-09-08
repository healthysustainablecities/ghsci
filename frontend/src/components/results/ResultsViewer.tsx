import { Box, Paper, Stack, Typography } from '@mui/material';
import type { ResultItem } from '../../generated/api';
import { ResultsMapViewer } from './ResultsMapViewer';

interface ResultsViewerProps {
  jobId?: string;
  /** Base API URL for data fetching */
  baseApiUrl?: string;
  /** Region to filter results by */
  region?: string;
  /** ResultItem array for the modular system */
  resultItems: ResultItem[];
}

export default function ResultsViewer({
  jobId,
  baseApiUrl = '/api/v1',
  region,
  resultItems,
}: ResultsViewerProps) {
  const hasMapData = resultItems.some(r =>
    ['raster', 'vector'].includes(r.type || '')
  );

  if (!jobId && !resultItems?.length) {
    return (
      <Paper sx={{ p: 3, textAlign: 'center' }}>
        <Typography variant="h6" gutterBottom>
          Results Viewer
        </Typography>
        <Typography color="text.secondary">
          Select a completed task to view its results, or browse available
          results below.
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
        <Paper
          sx={{
            p: 2,
            bgcolor: theme =>
              `rgba(${theme.vars.palette.primary.mainChannel} / 0.08)`,
          }}
        >
          <Typography variant="subtitle1">
            Viewing results for task: {jobId}
          </Typography>
        </Paper>
      )}

      {!resultItems?.length ? (
        <Paper sx={{ p: 3, textAlign: 'center' }}>
          <Typography color="text.secondary">
            No results available for this task.
          </Typography>
        </Paper>
      ) : hasMapData ? (
        <Paper sx={{ p: 0, overflow: 'hidden' }}>
          <ResultsMapViewer
            baseApiUrl={baseApiUrl}
            region={region}
            results={resultItems}
            height={600}
            showControls={true}
            showLegend={true}
            legendPosition="top-right"
            collapsibleLegend={true}
            showLayerNames={true}
          />
        </Paper>
      ) : (
        resultItems.map(result => (
          <Paper key={`${result.job_id}-${result.name}`} sx={{ p: 3 }}>
            <Stack spacing={2}>
              <Box>
                <Typography variant="h6" gutterBottom>
                  {result.name}
                </Typography>
                <Typography variant="body2" color="text.secondary">
                  Type: {result.type} | Job: {result.job_id}
                </Typography>
                {result.metadata && Object.keys(result.metadata).length > 0 && (
                  <Typography variant="caption" color="text.secondary">
                    {JSON.stringify(result.metadata, null, 2)}
                  </Typography>
                )}
              </Box>

              {result.type === 'table' && (
                <Box
                  sx={{
                    height: 400,
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    bgcolor: theme => theme.vars.palette.background.default,
                    borderRadius: 1,
                  }}
                >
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
