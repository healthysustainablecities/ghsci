import { Alert, Box, CircularProgress, Typography, useTheme } from '@mui/material';
import { lazy, useMemo } from 'react';
import { useLocation } from 'react-router-dom';
import { LazyComponentWrapper } from '../components/common/LazyComponentWrapper';
import { ResultsProvider, useResultsContext } from '../contexts/ResultsProvider';
import { useActiveProjectName } from '../hooks/useActiveProjectName';
import { useProjectTransition } from '../hooks/useProjectTransition';

const ResultsMapViewer = lazy(() => import('../components/results').then(m => ({ default: m.ResultsMapViewer })));

function ResultsContent({ taskId }: { taskId: string | null }) {
  const { results, isInitialLoading, error } = useResultsContext();
  const theme = useTheme();
  const toolbarHeight = theme.mixins.toolbar.minHeight;

  if (isInitialLoading) {
    return (
      <Box sx={{
        height: `calc(100vh - ${toolbarHeight}px)`,
        display: 'flex',
alignItems: 'center',
justifyContent: 'center',
      }}>
        <CircularProgress />
        <Typography sx={{ ml: 2 }}>Loading results…</Typography>
      </Box>
    );
  }

  if (error) {
    return (
      <Box sx={{
        height: `calc(100vh - ${toolbarHeight}px)`,
        display: 'flex',
alignItems: 'center',
justifyContent: 'center',
      }}>
        <Alert severity="error">Error loading results: {error.message}</Alert>
      </Box>
    );
  }

  return (
    <ResultsMapViewer
      key={1}
      baseApiUrl="http://localhost:8000/api/v1"
      taskId={taskId}
      results={results}
      height="100%"
      showControls={true}
      showLegend={true}
    />
  );
}

export default function ResultsHub() {
  const location = useLocation();
  const { isTransitioning } = useProjectTransition();
  const activeProject = useActiveProjectName();
  const selectedTaskId = useMemo(() => {
    try {
      const params = new URLSearchParams(location.search);
      return params.get('taskId');
    } catch {
      return null;
    }
  }, [location.search]);
  const theme = useTheme();
  const toolbarHeight = theme.mixins.toolbar.minHeight;

  if (isTransitioning || !activeProject) {
    return null;
  }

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
        right: 0,
      }}
    >
      <LazyComponentWrapper
        fallback={<Alert severity="info">Loading map viewer...</Alert>}
        errorFallback={<Alert severity="error">Failed to load map viewer. Please refresh the page.</Alert>}
      >
        <ResultsProvider taskId={selectedTaskId}>
          <ResultsContent taskId={selectedTaskId} />
        </ResultsProvider>
      </LazyComponentWrapper>
    </Box>
  );
}
