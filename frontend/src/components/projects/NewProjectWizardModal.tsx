import { Button, Dialog, DialogActions, DialogContent, DialogTitle } from '@mui/material';
import NewProjectWizard from './NewProjectWizard';

interface NewProjectWizardModalProps {
  open: boolean;
  onClose: () => void;
}

export default function NewProjectWizardModal({ open, onClose }: NewProjectWizardModalProps) {
  return (
    <Dialog open={open} onClose={onClose} maxWidth="md" fullWidth>
      <DialogTitle>New Project</DialogTitle>
      <DialogContent>
        <NewProjectWizard onClose={onClose} />
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
      </DialogActions>
    </Dialog>
  );
}
