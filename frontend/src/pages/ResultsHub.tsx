import { Alert, Box, useTheme } from '@mui/material';
import { lazy, Suspense, useState } from 'react';

const ResultsMapViewer = lazy(() => import('../components/results').then(m => ({ default: m.ResultsMapViewer })));

export default function ResultsHub() {
  const [selectedJobId] = useState<string | null>(null);
  const theme = useTheme();
  const toolbarHeight = theme.mixins.toolbar.minHeight;

  return (
    <Box
      sx={{
        height: `calc(100vh - ${toolbarHeight}px)`,
        width: '100%',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden', // Prevent any scrolling
        margin: 0,
        padding: 0,
        position: 'absolute',
        top: `${toolbarHeight}px`, // Position below AppBar
        left: 0,
        right: 0
      }}
    >
      <Suspense fallback={<Alert severity="info">Loading map viewer...</Alert>}>
        <ResultsMapViewer
          baseApiUrl="http://localhost:8000/api/v1"
          jobId={selectedJobId}
          height="100%"
          showControls={true}
          showLegend={true}
        />
      </Suspense>
    </Box>
  );
}
