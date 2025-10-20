import FolderOpenIcon from '@mui/icons-material/FolderOpen';
import {
    Box,
    Button,
    Dialog,
    DialogActions,
    DialogContent,
    DialogTitle,
    Stack,
    Typography,
} from '@mui/material';
import { useState } from 'react';
import { } from '../../generated/api';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useProjectsList } from '../../hooks/useProjectsList';
import { useProjectState } from '../../hooks/useProjectState';
import { useProjectTransition } from '../../hooks/useProjectTransition';
import ProjectGrid from './ProjectGrid';

interface OpenProjectModalProps {
  open: boolean;
  onClose: () => void;
  currentProject?: string;
}

export default function OpenProjectModal({ open, onClose }: OpenProjectModalProps) {
  const [switching, setSwitching] = useState(false);
  const { projects, isLoading, error } = useProjectsList();
  const activeProject = useActiveProjectName();
  const { withProjectTransition } = useProjectTransition();
  const { openProject } = useProjectState();

  const openAndClose = async (projectName: string) => {
    setSwitching(true);
    try {
      // Close the modal first so the global overlay is clearly visible
      onClose();
      await withProjectTransition('Opening project...', async () => {
        await openProject(projectName);
      });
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
              currentProject={activeProject && activeProject.length > 0 ? activeProject : undefined}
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
