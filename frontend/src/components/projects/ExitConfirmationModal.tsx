import { Button, Dialog, DialogActions, DialogContent, DialogContentText, DialogTitle } from '@mui/material';

interface ExitConfirmationModalProps {
  open: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  projectName?: string;
}

export default function ExitConfirmationModal({
  open,
  onConfirm,
  onCancel,
  projectName
}: ExitConfirmationModalProps) {
  return (
    <Dialog
      open={open}
      onClose={onCancel}
      maxWidth="sm"
      fullWidth
    >
      <DialogTitle>Exit Project Wizard?</DialogTitle>
      <DialogContent>
        <DialogContentText>
          {projectName
            ? `Are you sure you want to exit the project wizard? The project "${projectName}" will be deleted and all progress will be lost.`
            : 'Are you sure you want to exit the project wizard? All progress will be lost.'
          }
        </DialogContentText>
      </DialogContent>
      <DialogActions>
        <Button onClick={onCancel} color="primary">
          Continue Wizard
        </Button>
        <Button onClick={onConfirm} color="error" variant="contained">
          Exit & Delete Project
        </Button>
      </DialogActions>
    </Dialog>
  );
}
