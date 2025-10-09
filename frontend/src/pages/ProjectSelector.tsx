import { Box, Button, Container, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import ConfirmDialog from '../components/common/ConfirmDialog';
import ErrorMessage from '../components/common/ErrorMessage';
import LoadingOverlay from '../components/common/LoadingOverlay';
import NewProjectWizardModal from '../components/projects/NewProjectWizardModal';
import ProjectGrid from '../components/projects/ProjectGrid';
import { } from '../generated/api';
import { useProjectsList } from '../hooks/useProjectsList';
import { useToast } from '../hooks/useToast';
import { formatErrorMessage } from '../utils/errorMessages';

export default function ProjectSelector({ errorMessage }: { errorMessage?: string }) {
  const navigate = useNavigate();
  const { projects, isLoading, error: loadError, refetch, handleOpen, handleDelete } = useProjectsList();
  const [creating] = useState(false);
  const [wizardOpen, setWizardOpen] = useState(false);
  const [selecting, setSelecting] = useState(false);
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false);
  const [projectToDelete, setProjectToDelete] = useState<string | null>(null);
  const { showSuccess, showError } = useToast();

  // Project name validation is handled inside NewProjectForm

  // Project name validation handled by NewProjectForm

  // New project creation is handled by NewProjectForm

  const handleSelect = async (name: string) => {
    setSelecting(true);
    try {
      await handleOpen(name);
      showSuccess(`Switched to project "${name}"`);

      // Navigate to home page
      navigate('/');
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
        message={creating ? 'Creating project...' : 'Switching project...'}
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
                Start guided setup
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
