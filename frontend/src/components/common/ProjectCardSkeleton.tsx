import { Card, CardContent, Skeleton, Stack } from '@mui/material';

export default function ProjectCardSkeleton() {
  return (
    <Card>
      <CardContent>
        <Stack spacing={2}>
          {/* Project name */}
          <Skeleton variant="text" width="70%" height={32} />

          {/* Config path */}
          <Skeleton variant="text" width="90%" height={20} />

          {/* Button */}
          <Skeleton variant="rectangular" width="100%" height={36} sx={{ borderRadius: 1 }} />
        </Stack>
      </CardContent>
    </Card>
  );
}
