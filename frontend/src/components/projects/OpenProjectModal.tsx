import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import {
    Box,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Stack,
    Typography
} from '@mui/material';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { } from '../../generated/api';
import { useProjectsList } from '../../hooks/useProjectsList';
import ProjectGrid from './ProjectGrid';

interface OpenProjectModalProps {
  open: boolean;
  onClose: () => void;
  currentProject?: string;
}

export default function OpenProjectModal({ open, onClose }: OpenProjectModalProps) {
  const navigate = useNavigate();
  const [switching, setSwitching] = useState(false);
  const { projects, isLoading, error, handleOpen } = useProjectsList();

  const openAndClose = async (projectName: string) => {
    setSwitching(true);
    try {
      await handleOpen(projectName);
      onClose();
      navigate('/');
    } finally {
      setSwitching(false);
    }
  };

  const handleClose = () => {
    if (!switching) {
      onClose();
    }
  };

  return (
    <Dialog
      open={open}
      onClose={handleClose}
      maxWidth="md"
      fullWidth
    >
      <DialogTitle>
        <Stack direction="row" spacing={1} alignItems="center">
          <FolderOpenIcon />
          <Typography variant="h6">Open Project</Typography>
        </Stack>
      </DialogTitle>

      <DialogContent>
        <Stack spacing={2}>

          <Box sx={{ minHeight: 300 }}>
            <ProjectGrid
              projects={projects}
              loading={isLoading}
              error={error}
              onOpen={(name) => openAndClose(name)}
              spacing={2}
              dense
            />
          </Box>
        </Stack>
      </DialogContent>

      <DialogActions sx={{ px: 3, pb: 2 }}>
        <Button onClick={handleClose} disabled={switching}>
          Cancel
        </Button>
      </DialogActions>
    </Dialog>
  );
}
