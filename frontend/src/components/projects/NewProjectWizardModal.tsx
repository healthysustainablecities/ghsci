import { Button, Dialog, DialogActions, DialogContent, DialogTitle } from '@mui/material';
import { useEffect, useState } from 'react';
import { useDeleteProjectApiV1ProjectsProjectNameDelete } from '../../generated/api';
import { useToast } from '../../hooks/useToast';
import { formatErrorMessage } from '../../utils/errorMessages';
import ExitConfirmationModal from './ExitConfirmationModal';
import NewProjectWizard from './NewProjectWizard';

interface NewProjectWizardModalProps {
  open: boolean;
  onClose: () => void;
}

export default function NewProjectWizardModal({ open, onClose }: NewProjectWizardModalProps) {
  const [showExitConfirmation, setShowExitConfirmation] = useState(false);
  const [projectName, setProjectName] = useState<string | undefined>();
  const [skipConfirm, setSkipConfirm] = useState(false);
  const { mutateAsync: deleteProjectMut } = useDeleteProjectApiV1ProjectsProjectNameDelete();
  const { showError, showSuccess } = useToast();

  useEffect(() => {
    if (open) {
      const ae = document.activeElement as HTMLElement | null;
      if (ae && typeof ae.blur === 'function') ae.blur();
    }
  }, [open]);

  const handleClose = () => {
    if (skipConfirm) {
      onClose();
      return;
    }
    setShowExitConfirmation(true);
  };

  const handleConfirmExit = async () => {
    setShowExitConfirmation(false);

    // If a project was created, delete it
    if (projectName) {
      try {
        await deleteProjectMut({ projectName });
        showSuccess(`Project '${projectName}' deleted`);
      } catch (e: unknown) {
        showError(`Failed to delete project: ${formatErrorMessage(e)}`);
      }
    }

    onClose();
  };

  const handleCancelExit = () => {
    setShowExitConfirmation(false);
  };

  const handleWizardClose = (createdProjectName?: string) => {
    console.log('[NewProjectWizardModal] handleWizardClose called with:', createdProjectName);
    setProjectName(createdProjectName);
    setShowExitConfirmation(true);
  };

  return (
    <>
      <Dialog
        open={open}
        onClose={handleClose}
        maxWidth="md"
        fullWidth
        disableEscapeKeyDown={false}
      >
        <DialogTitle>New Project</DialogTitle>
        <DialogContent>
          <NewProjectWizard
            onProjectCreated={(pn) => setProjectName(pn)}
            onComplete={() => {
              // On successful completion, close dialog immediately
              console.log('[NewProjectWizardModal] onComplete called - closing without confirmation');
              setSkipConfirm(true);
              setShowExitConfirmation(false);
              onClose();
            }}
          />
        </DialogContent>
        <DialogActions>
          <Button onClick={handleClose} color="primary">
            Cancel
          </Button>
        </DialogActions>
      </Dialog>

      <ExitConfirmationModal
        open={showExitConfirmation}
        onConfirm={handleConfirmExit}
        onCancel={handleCancelExit}
        projectName={projectName}
      />
    </>
  );
}
