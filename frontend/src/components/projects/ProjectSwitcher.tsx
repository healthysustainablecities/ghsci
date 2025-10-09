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
import {
    useClearActiveProjectApiV1ProjectsActiveDelete,
} from '../../generated/api';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useProjectsList } from '../../hooks/useProjectsList';
import { useToast } from '../../hooks/useToast';
import { formatErrorMessage } from '../../utils/errorMessages';
import LoadingOverlay from '../common/LoadingOverlay';
import NewProjectModal from './NewProjectModal';
import OpenProjectModal from './OpenProjectModal';

export default function ProjectSwitcher() {
  const [anchorEl, setAnchorEl] = useState<null | HTMLElement>(null);
  const open = Boolean(anchorEl);
  const [switching, setSwitching] = useState(false);
  const [newProjectModalOpen, setNewProjectModalOpen] = useState(false);
  const [openProjectModalOpen, setOpenProjectModalOpen] = useState(false);

  const activeProject = useActiveProjectName();
  const { projects, handleOpen } = useProjectsList();
  const { mutateAsync: clearActiveProject } = useClearActiveProjectApiV1ProjectsActiveDelete();
  const { showSuccess, showError } = useToast();

  // activeProject provided by hook

  const handleProjectSelect = async (projectName: string) => {
    if (projectName === activeProject) return;

    setSwitching(true);
    try {
      await handleOpen(projectName);
      showSuccess(`Switched to project "${projectName}"`);
    } catch (error) {
      showError(formatErrorMessage(error));
    } finally {
      setSwitching(false);
    }
  };

  const handleMenuClick = (event: React.MouseEvent<HTMLButtonElement>) => {
    setAnchorEl(event.currentTarget);
  };

  const handleClose = () => {
    setAnchorEl(null);
  };

  const handleNewProject = () => {
    handleClose();
    setNewProjectModalOpen(true);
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
      await clearActiveProject();
      showSuccess('Project closed successfully');
      window.location.reload();
    } catch (error) {
      showError(formatErrorMessage(error));
      setSwitching(false);
    }
  };

  return (
    <>
      <LoadingOverlay
        open={switching}
        message="Switching project..."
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

        {activeProject !== 'No Project' && [
          <Divider key="divider" />,
          <MenuItem
            key="close"
            onClick={handleCloseProject}
          >
            <ListItemIcon>
              <Close fontSize="small" />
            </ListItemIcon>
            <ListItemText primary="Close" />
          </MenuItem>
        ]}
      </Menu>

      <NewProjectModal
        open={newProjectModalOpen}
        onClose={() => setNewProjectModalOpen(false)}
      />

      <OpenProjectModal
        open={openProjectModalOpen}
        onClose={() => setOpenProjectModalOpen(false)}
        currentProject={activeProject !== 'No Project' ? activeProject : undefined}
      />
    </>
  );
}
