import { Add, Close, FolderOpen, MoreVert } from '@mui/icons-material';
import {
    Box,
    Button,
    Divider,
    ListItemIcon,
    ListItemText,
    Menu,
    MenuItem,
    Typography,
} from '@mui/material';
import { useState } from 'react';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useProjectState } from '../../hooks/useProjectState';
import { useToast } from '../../hooks/useToast';
import { TaskService } from '../../services/TaskService';
import { formatErrorMessage } from '../../utils/errorMessages';
import { LoadingOverlay } from '../common/loading';
import NewProjectWizardModal from './NewProjectWizardModal';
import OpenProjectModal from './OpenProjectModal';

export default function ProjectSwitcher() {
  const [anchorEl, setAnchorEl] = useState<null | HTMLElement>(null);
  const open = Boolean(anchorEl);
  const [switching, setSwitching] = useState(false);
  const [newProjectWizardOpen, setNewProjectWizardOpen] = useState(false);
  const [openProjectModalOpen, setOpenProjectModalOpen] = useState(false);

  const activeProject = useActiveProjectName();
  const { closeProject } = useProjectState();
  const { showError } = useToast();
  const resetOnProjectSwitch = TaskService.onProjectSwitch;


  const handleMenuClick = (event: React.MouseEvent<HTMLButtonElement>) => {
    setAnchorEl(event.currentTarget);
  };

  const handleClose = () => {
    setAnchorEl(null);
  };

  const handleNewProject = () => {
    handleClose();
    setNewProjectWizardOpen(true);
  };

  const handleOpenProject = () => {
    handleClose();
    setOpenProjectModalOpen(true);
  };

  const handleCloseProject = async () => {
    if (switching) return;
    handleClose();
    setSwitching(true);
    try {
      // Ensure SSE is disconnected and task state is reset before switching
      try { resetOnProjectSwitch(); } catch {}
      await closeProject();
    } catch (error) {
      showError(formatErrorMessage(error));
    } finally {
      setSwitching(false);
    }
  };

  return (
    <>
      <LoadingOverlay
        open={switching}
        message="Closing project..."
      />

      <Box sx={{ display: 'flex', alignItems: 'center', gap: 1 }}>
        {/* Project Label */}
        <Typography
          variant="h6"
          sx={{
            color: 'inherit',
            fontWeight: 700,
            fontSize: '1rem',
            letterSpacing: '0.5px',
            textTransform: 'uppercase',
            opacity: 0.9,
            textAlign: 'center',
            flex: 1,
          }}
        >
          {activeProject}
        </Typography>

        {/* Three-dot Menu Button */}
        <Button
          onClick={handleMenuClick}
          disabled={switching}
          sx={{
            minWidth: 'auto',
            padding: '4px',
            color: 'rgba(255, 255, 255, 0.7)',
            '&:hover': {
              backgroundColor: 'rgba(255, 255, 255, 0.08)',
            },
          }}
        >
          <MoreVert />
        </Button>
      </Box>

      <Menu
        anchorEl={anchorEl}
        open={open}
        onClose={handleClose}
        disablePortal={false}
        keepMounted={false}
        anchorOrigin={{
          vertical: 'bottom',
          horizontal: 'left',
        }}
        transformOrigin={{
          vertical: 'top',
          horizontal: 'left',
        }}
        PaperProps={{
          sx: {
            minWidth: 240,
            maxHeight: 300,
            overflow: 'auto',
          },
        }}
      >

        {/* Actions */}
        <MenuItem onClick={handleNewProject}>
          <ListItemIcon>
            <Add fontSize="small" />
          </ListItemIcon>
          <ListItemText primary="New Project..." />
        </MenuItem>

        <MenuItem onClick={handleOpenProject}>
          <ListItemIcon>
            <FolderOpen fontSize="small" />
          </ListItemIcon>
          <ListItemText primary="Open Project..." />
        </MenuItem>

            {activeProject && [
          <Divider key="divider" />,
          <MenuItem
            key="close"
            onClick={handleCloseProject}
          >
            <ListItemIcon>
              <Close fontSize="small" />
            </ListItemIcon>
            <ListItemText primary="Close" />
          </MenuItem>,
        ]}
      </Menu>

      <NewProjectWizardModal
        open={newProjectWizardOpen}
        onClose={() => setNewProjectWizardOpen(false)}
      />

      <OpenProjectModal
        open={openProjectModalOpen}
        onClose={() => setOpenProjectModalOpen(false)}
        currentProject={activeProject !== 'No Project' ? activeProject : undefined}
      />
    </>
  );
}
