import { Box, Button, Container, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import ConfirmDialog from '../components/common/ConfirmDialog';
import ErrorMessage from '../components/common/ErrorMessage';
import LoadingOverlay from '../components/common/LoadingOverlay';
import NewProjectWizardModal from '../components/projects/NewProjectWizardModal';
import ProjectGrid from '../components/projects/ProjectGrid';
import { } from '../generated/api';
import { useActiveProjectName } from '../hooks/useActiveProjectName';
import { useProjectsList } from '../hooks/useProjectsList';
import { useProjectState } from '../hooks/useProjectState';
import { useProjectTransition } from '../hooks/useProjectTransition';
import { useToast } from '../hooks/useToast';
import { formatErrorMessage } from '../utils/errorMessages';

export default function ProjectSelector({ errorMessage }: { errorMessage?: string }) {
  const { projects, isLoading, error: loadError, refetch, handleDelete } = useProjectsList();
  const [creating] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [selecting, setSelecting] = useState(false);
  const { withProjectTransition } = useProjectTransition();
  const { openProject } = useProjectState();
  const activeProject = useActiveProjectName();
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [projectToDelete, setProjectToDelete] = useState<string | null>(null);
  const { showSuccess, showError } = useToast();

  // New project creation is handled by NewProjectWizardModal

  const handleSelect = async (name: string) => {
    setSelecting(true);
    try {
      await withProjectTransition('Opening project...', async () => {
        await openProject(name);
      });
    } catch (error) {
      showError(formatErrorMessage(error));
    } finally {
      setSelecting(false);
    }
  };

  const handleDeleteClick = (projectName: string) => {
    setProjectToDelete(projectName);
    setDeleteDialogOpen(true);
  };

  const handleDeleteConfirm = async () => {
    if (!projectToDelete) return;

    try {
      await handleDelete(projectToDelete);
      showSuccess(`Project "${projectToDelete}" deleted successfully`);
      setDeleteDialogOpen(false);
      setProjectToDelete(null);
      // refetch() is called automatically by the hook's onSuccess
    } catch (error) {
      showError(formatErrorMessage(error));
      setDeleteDialogOpen(false);
    }
  };

  const handleDeleteCancel = () => {
    setDeleteDialogOpen(false);
    setProjectToDelete(null);
  };

  return (
    <>
      <LoadingOverlay
        open={creating || selecting}
        message={creating ? 'Creating project...' : 'Opening project...'}
      />

      <Container maxWidth="lg" sx={{ py: 8 }}>
        <Stack spacing={4} alignItems="center">
          <Box textAlign="center">
            <Typography variant="h3" fontWeight={700}>GHSCI</Typography>
            <Typography variant="subtitle1" color="text.secondary">
              Select or create a project to get started
            </Typography>
          </Box>

          {errorMessage && (
            <ErrorMessage
              title="Setup Required"
              message={errorMessage}
              severity="warning"
            />
          )}

          {loadError ? (
            <ErrorMessage
              title="Failed to Load Projects"
              message={formatErrorMessage(loadError)}
              onRetry={() => refetch()}
            />
          ) : null}

          {/* Create section */}
          <Box sx={{ width: '100%' }}>
            <Typography variant="h6" sx={{ mb: 1 }}>
              Create a new project
            </Typography>
            <Stack direction={{ xs: 'column', sm: 'row' }} spacing={2}>
              <Button variant="contained" onClick={() => setWizardOpen(true)}>
                Start
              </Button>
            </Stack>
          </Box>

          {/* Open section */}
          <Box sx={{ width: '100%', mt: 2 }}>
            <Typography variant="h6" sx={{ mb: 1 }}>
              Open an existing project
            </Typography>
            <ProjectGrid
              projects={projects}
              loading={isLoading}
              error={loadError}
              onOpen={handleSelect}
              onDelete={(name) => handleDeleteClick(name)}
              spacing={3}
              currentProject={activeProject && activeProject.length > 0 ? activeProject : undefined}
            />
          </Box>
        </Stack>
      </Container>

      <ConfirmDialog
        open={deleteDialogOpen}
        title="Delete Project?"
        message={`Are you sure you want to delete "${projectToDelete}"? This action cannot be undone and will permanently delete all project data.`}
        confirmLabel="Delete"
        confirmColor="primary"
        onConfirm={handleDeleteConfirm}
        onCancel={handleDeleteCancel}
      />

      <NewProjectWizardModal open={wizardOpen} onClose={() => setWizardOpen(false)} />
    </>
  );
}
