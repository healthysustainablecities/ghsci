/**
 * Skeleton Components for Loading States
 * Provides consistent loading feedback across the application
 * Updated for MUI v7 with modern Grid2 and best practices
 */

import {
  Box,
  Card,
  CardContent,
  Container,
  List,
  ListItem,
  Paper,
  Skeleton,
  Stack,
} from '@mui/material';
import Grid from '@mui/material/Grid';

/**
 * Skeleton for Indicator Cards (Modern Grid-based layout)
 */
export function IndicatorCardSkeleton() {
  return (
    <Card
      sx={{
        height: '100%',
        minHeight: 280,
        display: 'flex',
        flexDirection: 'column',
      }}
    >
      <CardContent
        sx={{ flexGrow: 1, display: 'flex', flexDirection: 'column' }}
      >
        <Stack spacing={2} sx={{ height: '100%' }}>
          {/* Header */}
          <Box>
            <Skeleton
              variant="text"
              width="80%"
              height={32}
              sx={{ fontSize: '1.5rem' }}
            />
            <Skeleton
              variant="text"
              width="60%"
              height={20}
              sx={{ fontSize: '0.875rem' }}
            />
          </Box>

          {/* Description */}
          <Box sx={{ flexGrow: 1 }}>
            <Skeleton variant="text" width="100%" />
            <Skeleton variant="text" width="90%" />
            <Skeleton variant="text" width="70%" />
          </Box>

          {/* Metadata chips */}
          <Stack direction="row" spacing={1} flexWrap="wrap">
            <Skeleton
              variant="rounded"
              width={60}
              height={28}
              sx={{ borderRadius: 2 }}
            />
            <Skeleton
              variant="rounded"
              width={80}
              height={28}
              sx={{ borderRadius: 2 }}
            />
          </Stack>

          {/* Action area */}
          <Box sx={{ mt: 'auto' }}>
            <Skeleton
              variant="rounded"
              width="100%"
              height={40}
              sx={{ borderRadius: 1 }}
            />
          </Box>
        </Stack>
      </CardContent>
    </Card>
  );
}

/**
 * Skeleton for Indicator List (compact view)
 */
export function IndicatorListSkeleton({ count = 5 }: { count?: number }) {
  return (
    <List>
      {Array.from({ length: count }).map((_, index) => (
        <ListItem key={index} sx={{ py: 2 }}>
          <Stack
            direction="row"
            spacing={2}
            sx={{ width: '100%', alignItems: 'center' }}
          >
            {/* Checkbox */}
            <Skeleton variant="rectangular" width={20} height={20} />

            {/* Content */}
            <Box sx={{ flexGrow: 1 }}>
              <Skeleton variant="text" width="60%" height={24} />
              <Skeleton variant="text" width="80%" height={20} />
            </Box>

            {/* Settings icon */}
            <Skeleton variant="circular" width={24} height={24} />
          </Stack>
        </ListItem>
      ))}
    </List>
  );
}

/**
 * Skeleton for Job List Items
 */
export function JobListItemSkeleton() {
  return (
    <Card sx={{ mb: 2 }}>
      <CardContent>
        <Stack direction="row" spacing={2} alignItems="center">
          {/* Status indicator */}
          <Skeleton variant="circular" width={40} height={40} />

          {/* Content */}
          <Box sx={{ flexGrow: 1 }}>
            <Stack
              direction="row"
              justifyContent="space-between"
              alignItems="start"
              sx={{ mb: 1 }}
            >
              <Skeleton variant="text" width="50%" height={24} />
              <Skeleton variant="text" width="20%" height={20} />
            </Stack>

            <Skeleton variant="text" width="80%" height={20} />

            {/* Progress bar */}
            <Box sx={{ mt: 1 }}>
              <Skeleton
                variant="rectangular"
                width="100%"
                height={6}
                sx={{ borderRadius: 1 }}
              />
            </Box>
          </Box>

          {/* Action buttons */}
          <Stack direction="row" spacing={1}>
            <Skeleton
              variant="rectangular"
              width={32}
              height={32}
              sx={{ borderRadius: 1 }}
            />
            <Skeleton
              variant="rectangular"
              width={32}
              height={32}
              sx={{ borderRadius: 1 }}
            />
          </Stack>
        </Stack>
      </CardContent>
    </Card>
  );
}

/**
 * Skeleton for Job Monitoring Dashboard (Modern responsive layout)
 */
export function JobDashboardSkeleton() {
  return (
    <Container maxWidth="lg" sx={{ py: 3 }}>
      <Stack spacing={4}>
        {/* Header with responsive filters */}
        <Box>
          <Skeleton
            variant="text"
            width="40%"
            height={40}
            sx={{ mb: 3, fontSize: '2rem' }}
          />
          <Grid container spacing={2}>
            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
              <Skeleton variant="rounded" width="100%" height={40} />
            </Grid>
            <Grid size={{ xs: 12, sm: 6, md: 3 }}>
              <Skeleton variant="rounded" width="100%" height={40} />
            </Grid>
            <Grid size={{ xs: 12, sm: 6, md: 2 }}>
              <Skeleton variant="rounded" width="100%" height={40} />
            </Grid>
            <Grid size={{ xs: 12, sm: 6, md: 2 }}>
              <Skeleton variant="rounded" width="100%" height={40} />
            </Grid>
          </Grid>
        </Box>

        {/* Job grid layout */}
        <Grid container spacing={3}>
          {Array.from({ length: 6 }).map((_, index) => (
            <Grid key={index} size={{ xs: 12, md: 6, lg: 4 }}>
              <JobListItemSkeleton />
            </Grid>
          ))}
        </Grid>
      </Stack>
    </Container>
  );
}

/**
 * Skeleton for Settings Page (Modern responsive form layout)
 */
export function SettingsPageSkeleton() {
  return (
    <Container maxWidth="md" sx={{ py: 4 }}>
      <Stack spacing={4}>
        {/* Page title */}
        <Skeleton
          variant="text"
          width="30%"
          height={56}
          sx={{ fontSize: '3rem' }}
        />

        {/* Settings sections with responsive layout */}
        {Array.from({ length: 3 }).map((_, sectionIndex) => (
          <Paper
            key={sectionIndex}
            elevation={1}
            sx={{
              p: { xs: 2, sm: 3 },
              borderRadius: 2,
            }}
          >
            <Skeleton
              variant="text"
              width="25%"
              height={36}
              sx={{ mb: 3, fontSize: '1.5rem' }}
            />

            <Grid container spacing={3}>
              {Array.from({ length: 4 }).map((_, fieldIndex) => (
                <Grid key={fieldIndex} size={{ xs: 12, sm: 6 }}>
                  <Stack spacing={1}>
                    <Skeleton
                      variant="text"
                      width="60%"
                      height={24}
                      sx={{ fontSize: '0.875rem' }}
                    />
                    <Skeleton
                      variant="rounded"
                      width="100%"
                      height={56}
                      sx={{ borderRadius: 1 }}
                    />
                  </Stack>
                </Grid>
              ))}
            </Grid>
          </Paper>
        ))}

        {/* Action buttons with responsive layout */}
        <Grid container spacing={2} justifyContent="flex-end">
          <Grid size={{ xs: 12, sm: 'auto' }}>
            <Skeleton
              variant="rounded"
              width="100%"
              height={42}
              sx={{ borderRadius: 1, minWidth: { sm: 100 } }}
            />
          </Grid>
          <Grid size={{ xs: 12, sm: 'auto' }}>
            <Skeleton
              variant="rounded"
              width="100%"
              height={42}
              sx={{ borderRadius: 1, minWidth: { sm: 120 } }}
            />
          </Grid>
        </Grid>
      </Stack>
    </Container>
  );
}

/**
 * Skeleton for Map Container
 */
export function MapContainerSkeleton() {
  return (
    <Paper
      sx={{
        width: '100%',
        height: 400,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        bgcolor: theme => theme.vars.palette.background.default,
        border: '1px solid',
        borderColor: 'divider',
      }}
    >
      <Stack alignItems="center" spacing={2}>
        <Skeleton
          variant="rectangular"
          width={60}
          height={60}
          sx={{ borderRadius: 1 }}
        />
        <Skeleton variant="text" width={150} height={20} />
        <Skeleton variant="text" width={200} height={16} />
      </Stack>
    </Paper>
  );
}

/**
 * Skeleton for Data Grid/Table
 */
export function DataGridSkeleton({
  rows = 5,
  columns = 4,
}: {
  rows?: number;
  columns?: number;
}) {
  return (
    <Paper sx={{ width: '100%', overflow: 'hidden' }}>
      {/* Header */}
      <Box sx={{ p: 2, borderBottom: 1, borderColor: 'divider' }}>
        <Stack direction="row" spacing={2}>
          {Array.from({ length: columns }).map((_, colIndex) => (
            <Box key={colIndex} sx={{ flex: 1 }}>
              <Skeleton variant="text" width="80%" height={24} />
            </Box>
          ))}
        </Stack>
      </Box>

      {/* Rows */}
      {Array.from({ length: rows }).map((_, rowIndex) => (
        <Box
          key={rowIndex}
          sx={{ p: 2, borderBottom: 1, borderColor: 'divider' }}
        >
          <Stack direction="row" spacing={2}>
            {Array.from({ length: columns }).map((_, colIndex) => (
              <Box key={colIndex} sx={{ flex: 1 }}>
                <Skeleton variant="text" width="90%" height={20} />
              </Box>
            ))}
          </Stack>
        </Box>
      ))}
    </Paper>
  );
}

/**
 * Skeleton for Form Components
 */
export function FormSkeleton({ fields = 5 }: { fields?: number }) {
  return (
    <Stack spacing={3}>
      {Array.from({ length: fields }).map((_, index) => (
        <Box key={index}>
          <Skeleton variant="text" width="25%" height={20} sx={{ mb: 1 }} />
          <Skeleton
            variant="rectangular"
            width="100%"
            height={56}
            sx={{ borderRadius: 1 }}
          />
        </Box>
      ))}

      {/* Form actions */}
      <Stack
        direction="row"
        spacing={2}
        justifyContent="flex-end"
        sx={{ mt: 3 }}
      >
        <Skeleton
          variant="rectangular"
          width={80}
          height={36}
          sx={{ borderRadius: 1 }}
        />
        <Skeleton
          variant="rectangular"
          width={100}
          height={36}
          sx={{ borderRadius: 1 }}
        />
      </Stack>
    </Stack>
  );
}

/**
 * Generic Page Skeleton (Modern responsive layout)
 */
export function PageSkeleton({
  showHeader = true,
  showSidebar = false,
  contentBlocks = 3,
}: {
  showHeader?: boolean;
  showSidebar?: boolean;
  contentBlocks?: number;
}) {
  return (
    <Box sx={{ minHeight: '100vh', display: 'flex', flexDirection: 'column' }}>
      {/* Header */}
      {showHeader && (
        <Paper
          elevation={1}
          sx={{
            p: { xs: 2, sm: 3 },
            borderRadius: 0,
            borderBottom: 1,
            borderColor: 'divider',
          }}
        >
          <Grid container spacing={2} alignItems="center">
            <Grid size={{ xs: 6, sm: 4 }}>
              <Skeleton variant="text" width="80%" height={40} />
            </Grid>
            <Grid size={{ xs: 6, sm: 8 }}>
              <Grid container spacing={2} justifyContent="flex-end">
                <Grid size={{ xs: 12, sm: 'auto' }}>
                  <Skeleton
                    variant="rounded"
                    width="100%"
                    height={36}
                    sx={{ minWidth: { sm: 120 } }}
                  />
                </Grid>
                <Grid size={{ xs: 12, sm: 'auto' }}>
                  <Skeleton
                    variant="rounded"
                    width="100%"
                    height={36}
                    sx={{ minWidth: { sm: 100 } }}
                  />
                </Grid>
              </Grid>
            </Grid>
          </Grid>
        </Paper>
      )}

      <Grid container sx={{ flexGrow: 1 }}>
        {/* Sidebar */}
        {showSidebar && (
          <Grid
            size={{ xs: 12, md: 3, lg: 2 }}
            sx={{
              borderRight: { md: 1 },
              borderColor: 'divider',
              p: { xs: 2, sm: 3 },
            }}
          >
            <Stack spacing={2}>
              {Array.from({ length: 6 }).map((_, index) => (
                <Skeleton
                  key={index}
                  variant="rounded"
                  width="100%"
                  height={48}
                  sx={{ borderRadius: 1.5 }}
                />
              ))}
            </Stack>
          </Grid>
        )}

        {/* Main content */}
        <Grid
          size={{ xs: 12, md: showSidebar ? 9 : 12, lg: showSidebar ? 10 : 12 }}
        >
          <Container maxWidth="lg" sx={{ py: { xs: 2, sm: 4 } }}>
            <Grid container spacing={4}>
              {Array.from({ length: contentBlocks }).map((_, index) => (
                <Grid key={index} size={12}>
                  <Stack spacing={3}>
                    <Skeleton
                      variant="text"
                      width="40%"
                      height={48}
                      sx={{ fontSize: '2rem' }}
                    />
                    <Paper
                      elevation={1}
                      sx={{
                        p: { xs: 2, sm: 3 },
                        borderRadius: 2,
                      }}
                    >
                      <Grid container spacing={3}>
                        <Grid size={{ xs: 12, md: 8 }}>
                          <Stack spacing={2}>
                            <Skeleton variant="text" width="100%" />
                            <Skeleton variant="text" width="90%" />
                            <Skeleton variant="text" width="80%" />
                          </Stack>
                        </Grid>
                        <Grid size={{ xs: 12, md: 4 }}>
                          <Skeleton
                            variant="rounded"
                            width="100%"
                            height={200}
                            sx={{ borderRadius: 2 }}
                          />
                        </Grid>
                      </Grid>
                    </Paper>
                  </Stack>
                </Grid>
              ))}
            </Grid>
          </Container>
        </Grid>
      </Grid>
    </Box>
  );
}

/**
 * Skeleton for Empty States (when no data is available)
 */
export function EmptyStateSkeleton() {
  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        minHeight: 300,
        textAlign: 'center',
        py: 4,
      }}
    >
      <Skeleton variant="circular" width={80} height={80} sx={{ mb: 2 }} />
      <Skeleton variant="text" width="60%" height={24} sx={{ mb: 1 }} />
      <Skeleton variant="text" width="80%" height={20} sx={{ mb: 3 }} />
      <Skeleton
        variant="rectangular"
        width={120}
        height={36}
        sx={{ borderRadius: 1 }}
      />
    </Box>
  );
}

export default {
  IndicatorCard: IndicatorCardSkeleton,
  IndicatorList: IndicatorListSkeleton,
  TaskListItem: JobListItemSkeleton,
  JobDashboard: JobDashboardSkeleton,
  SettingsPage: SettingsPageSkeleton,
  MapContainer: MapContainerSkeleton,
  DataGrid: DataGridSkeleton,
  Form: FormSkeleton,
  Page: PageSkeleton,
  EmptyState: EmptyStateSkeleton,
};
