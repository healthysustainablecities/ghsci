/**
 * Performance Monitor Component
 *
 * Debug component for monitoring application performance
 * and displaying performance metrics.
 */

import { Box, Button, Card, CardContent, Chip, Stack, Typography } from '@mui/material';
import { useEffect, useState } from 'react';
import { FEATURES } from '../../config/features';
import { bundleAnalyzer, memoryManager, performanceMonitor } from '../../utils/performance';

export function PerformanceMonitor() {
  // Only render if performance monitoring is enabled
  if (!FEATURES.PERFORMANCE_MONITORING) {
    return null;
  }

  const [metrics, setMetrics] = useState(performanceMonitor.getMetrics());
  const [memoryHistory, setMemoryHistory] = useState<number[]>([]);
  const [bundleInfo, setBundleInfo] = useState(bundleAnalyzer.analyzeBundle());

  useEffect(() => {
    // Start monitoring
    performanceMonitor.startMonitoring();
    memoryManager.startMonitoring();

    // Update metrics every second
    const interval = setInterval(() => {
      setMetrics(performanceMonitor.getMetrics());
      setMemoryHistory(memoryManager.getMemoryHistory());
    }, 1000);

    return () => {
      clearInterval(interval);
      performanceMonitor.stopMonitoring();
    };
  }, []);

  const averageMetrics = performanceMonitor.getAverageMetrics();
  const recommendations = bundleAnalyzer.getRecommendations();
  const hasMemoryLeak = memoryManager.checkForMemoryLeaks();

  const formatBytes = (bytes: number): string => {
    if (bytes === 0) return '0 Bytes';
    const k = 1024;
    const sizes = ['Bytes', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return `${parseFloat((bytes / Math.pow(k, i)).toFixed(2))} ${sizes[i]}`;
  };

  const formatTime = (ms: number): string => {
    if (ms < 1000) return `${ms.toFixed(2)}ms`;
    return `${(ms / 1000).toFixed(2)}s`;
  };

  return (
    <Box sx={{ p: 2 }}>
      <Typography variant="h5" gutterBottom>
        Performance Monitor
      </Typography>

      <Stack spacing={2}>
        {/* Performance Metrics */}
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>
              Performance Metrics
            </Typography>
            <Stack direction="row" spacing={2} flexWrap="wrap">
              <Chip
                label={`Load Time: ${formatTime(averageMetrics.loadTime || 0)}`}
                color="primary"
                variant="outlined"
              />
              <Chip
                label={`Render Time: ${formatTime(averageMetrics.renderTime || 0)}`}
                color="secondary"
                variant="outlined"
              />
              {averageMetrics.mapRenderTime && (
                <Chip
                  label={`Map Render: ${formatTime(averageMetrics.mapRenderTime)}`}
                  color="info"
                  variant="outlined"
                />
              )}
              {averageMetrics.spatialQueryTime && (
                <Chip
                  label={`Spatial Query: ${formatTime(averageMetrics.spatialQueryTime)}`}
                  color="warning"
                  variant="outlined"
                />
              )}
            </Stack>
          </CardContent>
        </Card>

        {/* Memory Usage */}
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>
              Memory Usage
            </Typography>
            <Stack direction="row" spacing={2} alignItems="center">
              <Chip
                label={`Current: ${formatBytes(memoryManager.getMemoryUsage())}`}
                color={hasMemoryLeak ? 'error' : 'success'}
                variant="outlined"
              />
              {hasMemoryLeak && (
                <Chip
                  label="Memory Leak Detected"
                  color="error"
                  variant="filled"
                />
              )}
              <Button
                size="small"
                onClick={() => memoryManager.forceGC()}
                variant="outlined"
              >
                Force GC
              </Button>
            </Stack>
          </CardContent>
        </Card>

        {/* Bundle Information */}
        <Card>
          <CardContent>
            <Typography variant="h6" gutterBottom>
              Bundle Information
            </Typography>
            <Stack spacing={1}>
              {bundleInfo.map((bundle, index) => (
                <Box key={index} sx={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <Typography variant="body2">
                    {bundle.name} {bundle.isSpatial && '(Spatial)'}
                  </Typography>
                  <Stack direction="row" spacing={1}>
                    <Chip
                      label={formatBytes(bundle.size)}
                      size="small"
                      variant="outlined"
                    />
                    <Chip
                      label={`${formatBytes(bundle.gzippedSize)} (gzipped)`}
                      size="small"
                      color="info"
                      variant="outlined"
                    />
                  </Stack>
                </Box>
              ))}
            </Stack>
          </CardContent>
        </Card>

        {/* Recommendations */}
        {recommendations.length > 0 && (
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom>
                Performance Recommendations
              </Typography>
              <Stack spacing={1}>
                {recommendations.map((recommendation, index) => (
                  <Typography key={index} variant="body2" color="text.secondary">
                    • {recommendation}
                  </Typography>
                ))}
              </Stack>
            </CardContent>
          </Card>
        )}

        {/* Memory History Chart */}
        {memoryHistory.length > 0 && (
          <Card>
            <CardContent>
              <Typography variant="h6" gutterBottom>
                Memory Usage History
              </Typography>
              <Box sx={{ height: 200, display: 'flex', alignItems: 'end', gap: 0.5 }}>
                {memoryHistory.slice(-50).map((usage, index) => (
                  <Box
                    key={index}
                    sx={{
                      height: `${(usage / Math.max(...memoryHistory)) * 100}%`,
                      width: '100%',
                      backgroundColor: hasMemoryLeak ? 'error.main' : 'primary.main',
                      minHeight: 1,
                    }}
                  />
                ))}
              </Box>
            </CardContent>
          </Card>
        )}
      </Stack>
    </Box>
  );
}
