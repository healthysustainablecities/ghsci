import FolderIcon from '@mui/icons-material/Folder';
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, Typography } from '@mui/material';
import { useState } from 'react';
import NewProjectForm from './NewProjectForm';

interface NewProjectModalProps {
  open: boolean;
  onClose: () => void;
}

export default function NewProjectModal({ open, onClose }: NewProjectModalProps) {
  const [creating, setCreating] = useState(false);

  const handleClose = () => {
    if (!creating) {
      onClose();
    }
  };

  return (
    <Dialog
      open={open}
      onClose={handleClose}
      maxWidth="sm"
      fullWidth
    >
      <DialogTitle>
        <Stack direction="row" spacing={1} alignItems="center">
          <FolderIcon />
          <Typography variant="h6">New Project</Typography>
        </Stack>
      </DialogTitle>

      <DialogContent>
        <NewProjectForm autoFocus variant="modal" onCreated={() => onClose()} />
      </DialogContent>

      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={handleClose} disabled={creating}>
          Cancel
        </Button>
        <Button variant="contained" onClick={() => onClose()} disabled={creating}>Close</Button>
      </DialogActions>
    </Dialog>
  );
}
