import DeleteIcon from '@mui/icons-material/Delete';
import { Card, CardActionArea, CardContent, CardHeader, Chip, Grid, IconButton, Stack, Tooltip, Typography } from '@mui/material';

export interface ProjectGridProps {
  projects: Array<{ name: string }>;
  loading?: boolean;
  error?: unknown;
  onOpen: (projectName: string) => void;
  onDelete?: (projectName: string) => void;
  spacing?: number;
  dense?: boolean;
  currentProject?: string;
}

export default function ProjectGrid({ projects, loading, error, onOpen, onDelete, spacing = 3, dense = false, currentProject }: ProjectGridProps) {
  if (loading) {
    return (
      <Grid container spacing={spacing}>
        {[1, 2, 3, 4].map((i) => (
          <Grid size={{ xs: 12, sm: 6, md: 4, lg: 3 }} key={i}>
            <Card>
              <CardContent>
                <Typography variant="body2" color="text.secondary">Loading...</Typography>
              </CardContent>
            </Card>
          </Grid>
        ))}
      </Grid>
    );
  }

  if (error) {
    return (
      <Typography color="text.secondary">Failed to load projects.</Typography>
    );
  }

  if (!projects.length) {
    return (
      <Typography color="text.secondary">No projects found.</Typography>
    );
  }

  return (
    <Grid container spacing={spacing}>
      {projects.map((p) => (
        <Grid size={{ xs: 12, sm: 6, md: 4, lg: 3 }} key={p.name}>
          <Card sx={{ display: 'flex', flexDirection: 'column', height: '100%', opacity: p.name === currentProject ? 0.6 : 1 }} aria-disabled={p.name === currentProject}
          >
            <CardHeader
              titleTypographyProps={{ variant: dense ? 'subtitle1' : 'h6' }}
              title={
                <Stack direction="row" spacing={1} alignItems="center">
                  <Typography variant={dense ? 'subtitle1' : 'h6'} component="span">
                    {p.name}
                  </Typography>
                  {p.name === 'example' && (
                    <Chip
                      label="Example"
                      size="small"
                      color="primary"
                      variant="outlined"
                    />
                  )}
                  {currentProject && p.name === currentProject && (
                    <Chip
                      label="Current"
                      size="small"
                      color="default"
                      variant="outlined"
                    />
                  )}
                </Stack>
              }
              action={onDelete && p.name !== 'example' ? (
                <Tooltip title="Delete project">
                  <span>
                    <IconButton
                      onClick={() => onDelete(p.name)}
                      size="small"
                      aria-label={`Delete project ${p.name}`}
                    >
                      <DeleteIcon />
                    </IconButton>
                  </span>
                </Tooltip>
              ) : undefined}
            />
            <CardActionArea
              disabled={currentProject === p.name}
              onClick={currentProject === p.name ? undefined : () => onOpen(p.name)}
              sx={{ flexGrow: 1, cursor: currentProject === p.name ? 'not-allowed' : 'pointer' }}
              aria-disabled={currentProject === p.name}
            >
              <CardContent>
                <Typography variant="body2" color="text.secondary">
                  {p.name === 'example'
                    ? 'Try out the app with sample data from Las Palmas'
                    : 'Click to open project'
                  }
                </Typography>
              </CardContent>
            </CardActionArea>
          </Card>
        </Grid>
      ))}
    </Grid>
  );
}
