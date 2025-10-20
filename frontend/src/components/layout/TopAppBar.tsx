import {
    Add as AddIcon,
    BarChart as BarChartIcon,
    Close as CloseIcon,
    FolderOpen as FolderOpenIcon,
    Map as MapIcon,
    Menu as MenuIcon,
    Settings as SettingsIcon,
} from '@mui/icons-material';
import {
    AppBar,
    Badge,
    Box,
    Container,
    Divider,
    Drawer,
    IconButton,
    List,
    ListItem,
    ListItemButton,
    ListItemIcon,
    ListItemText,
    Toolbar,
    Tooltip,
    Typography,
} from '@mui/material';
import { useQueryClient } from '@tanstack/react-query';
import { useState } from 'react';
import { Link as RouterLink, useNavigate } from 'react-router-dom';
import { useReloadSettingsEndpointApiV1SettingsReloadPost } from '../../generated/api';
import { useActiveProjectName } from '../../hooks/useActiveProjectName';
import { useIsProjectReady } from '../../hooks/useIsProjectReady';
import { useProjectState } from '../../hooks/useProjectState';
import { useProjectTransition } from '../../hooks/useProjectTransition';
import { useResultsBadges } from '../../hooks/useResultsBadges';
import { useToast } from '../../hooks/useToast';
import { formatErrorMessage } from '../../utils/errorMessages';
import { LoadingOverlay } from '../common/loading';
import { ThemeToggle } from '../common/ThemeToggle';
import NewProjectWizardModal from '../projects/NewProjectWizardModal';
import OpenProjectModal from '../projects/OpenProjectModal';
import ProjectSwitcher from '../projects/ProjectSwitcher';
import { useResultsData } from '../results/hooks/useResultsData';

// No props currently used for TopAppBar

export default function TopAppBar() {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [mobileDrawerOpen, setMobileDrawerOpen] = useState(false);
  const [newProjectWizardOpen, setNewProjectWizardOpen] = useState(false);
  const [openProjectModalOpen, setOpenProjectModalOpen] = useState(false);
  const [switching, setSwitching] = useState(false);
  const { withProjectTransition } = useProjectTransition();
  const { closeProject } = useProjectState();
  const { mutateAsync: reloadSettings } = useReloadSettingsEndpointApiV1SettingsReloadPost();
  const { showSuccess, showError } = useToast();

  const activeProject = useActiveProjectName();
  const { isTransitioning } = useProjectTransition();
  const ready = useIsProjectReady();
  const showProjectLoading = !ready;
  const hasActiveProject = ready && !!activeProject;

  // Check if there are results available
  const { results, isLoading: resultsLoading } = useResultsData();
  const hasResults = results && results.length > 0;
  const { indicatorCount } = useResultsBadges();


  const handleMobileDrawerToggle = () => {
    setMobileDrawerOpen(!mobileDrawerOpen);
  };

  const handleMobileDrawerClose = () => {
    setMobileDrawerOpen(false);
  };

  const handleNewProject = () => {
    handleMobileDrawerClose();
    setNewProjectWizardOpen(true);
  };

  const handleOpenProject = () => {
    handleMobileDrawerClose();
    setOpenProjectModalOpen(true);
  };

  const handleCloseProject = async () => {
    if (switching) return;
    handleMobileDrawerClose();
    setSwitching(true);
    try {
      await closeProject();
    } catch (error) {
      showError(formatErrorMessage(error));
    } finally {
      setSwitching(false);
    }
  };

  const handleSettingsClick = () => {
    navigate('/settings');
    handleMobileDrawerClose();
  };

  const handleHomeClick = () => {
    navigate('/');
    handleMobileDrawerClose();
  };

  const handleResultsClick = () => {
    if (hasResults) {
      navigate('/results');
      handleMobileDrawerClose();
    }
  };

  return (
    <>
      <AppBar position="fixed" sx={{ zIndex: theme => theme.zIndex.drawer + 1 }}>
        <Container maxWidth="xl">
          <Toolbar disableGutters>
            {/* Mobile hamburger menu button */}
            <IconButton
              size="large"
              edge="start"
              color="inherit"
              aria-label="open menu"
              onClick={handleMobileDrawerToggle}
              sx={{ mr: 2, display: { xs: 'block', md: 'none' } }}
            >
              <MenuIcon />
            </IconButton>

            {/* GHSCI Logo/Brand */}
            <Typography
              variant="h6"
              noWrap
              component={RouterLink}
              to="/"
              sx={{
                mr: 2,
                display: { xs: 'flex', md: 'flex' },
                fontFamily: 'monospace',
                fontWeight: 700,
                letterSpacing: '.3rem',
                color: 'inherit',
                textDecoration: 'none',
                flexGrow: { xs: 1, md: 0 },
              }}
            >
              GHSCI
            </Typography>

            {/* Spacer to push content to the right */}
            <Box sx={{ flexGrow: 1, display: { xs: 'none', md: 'block' } }} />

            {/* Right side items - Desktop only */}
            <Box sx={{ display: { xs: 'none', md: 'flex' }, alignItems: 'center', gap: 1 }}>
              {/* Project Switcher */}
              <ProjectSwitcher />

              {/* Separator */}
              <Divider
                orientation="vertical"
                flexItem
                sx={{
                  height: '32px',
                  borderColor: 'rgba(255, 255, 255, 0.23)',
                  mx: 1,
                  alignSelf: 'center',
                }}
              />

              {/* Indicators Button */}
              <Tooltip title="Indicators" placement="bottom">
                <IconButton
                  size="large"
                  color="inherit"
                  onClick={handleHomeClick}
                >
                  <BarChartIcon />
                </IconButton>
              </Tooltip>

              {/* Results Button with numeric badge only */}
              <Tooltip
                title={hasResults ? `Results${indicatorCount ? ` (${indicatorCount})` : ''}` : 'No results available'}
                placement="bottom"
              >
                <span>
                  <Box sx={{ position: 'relative', display: 'inline-flex' }}>
                    <IconButton
                      size="large"
                      color="inherit"
                      onClick={handleResultsClick}
                      disabled={!hasResults}
                      aria-label={hasResults ? `Open results${indicatorCount ? `, ${indicatorCount} indicators` : ''}` : 'No results available'}
                    >
                      {indicatorCount > 0 ? (
                        <Badge
                          badgeContent={indicatorCount}
                          color="primary"
                          overlap="circular"
                          sx={{
                            '& .MuiBadge-badge': {
                              right: -2,
                              bottom: -2,
                              top: 'auto',
                            },
                          }}
                        >
                          <MapIcon />
                        </Badge>
                      ) : (
                        <MapIcon />
                      )}
                    </IconButton>
                  </Box>
                </span>
              </Tooltip>

              {/* Settings Button */}
              <Tooltip title="Settings" placement="bottom">
                <IconButton
                  size="large"
                  color="inherit"
                  onClick={handleSettingsClick}
                >
                  <SettingsIcon />
                </IconButton>
              </Tooltip>

              {/* Theme Toggle */}
              <ThemeToggle size="small" />
            </Box>
          </Toolbar>
        </Container>
      </AppBar>

      {/* Mobile Drawer */}
      <Drawer
        anchor="left"
        open={mobileDrawerOpen}
        onClose={handleMobileDrawerClose}
        sx={{
          display: { xs: 'block', md: 'none' },
          '& .MuiDrawer-paper': {
            width: 280,
            pt: 8, // Account for AppBar height
          },
        }}
      >
        <Box sx={{ p: 2 }}>
          {/* Current Project Display */}
          <Typography variant="overline" sx={{ px: 2, color: 'text.secondary' }}>
            Current Project
          </Typography>
          {showProjectLoading ? null : (
            <Typography
              variant="body1"
              sx={{
                px: 2,
                py: 1,
                mb: 2,
                fontWeight: 600,
                color: 'primary.main',
              }}
            >
              {activeProject}
            </Typography>
          )}

          {/* Project Actions */}
          <List>
            <ListItem disablePadding>
              <ListItemButton onClick={handleNewProject}>
                <ListItemIcon>
                  <AddIcon />
                </ListItemIcon>
                <ListItemText primary="New Project ..." />
              </ListItemButton>
            </ListItem>

            <ListItem disablePadding>
              <ListItemButton onClick={handleOpenProject}>
                <ListItemIcon>
                  <FolderOpenIcon />
                </ListItemIcon>
                <ListItemText primary="Open Project ..." />
              </ListItemButton>
            </ListItem>

            {hasActiveProject && (
              <ListItem disablePadding>
                <ListItemButton onClick={handleCloseProject}>
                  <ListItemIcon>
                    <CloseIcon />
                  </ListItemIcon>
                  <ListItemText primary="Close Project" />
                </ListItemButton>
              </ListItem>
            )}
          </List>

          <Divider sx={{ my: 2 }} />

          {/* Navigation items */}
          <List>
            <ListItem disablePadding>
              <ListItemButton onClick={handleHomeClick}>
                <ListItemIcon>
                  <BarChartIcon />
                </ListItemIcon>
                <ListItemText primary="Indicators" />
              </ListItemButton>
            </ListItem>

            <ListItem disablePadding>
              <Tooltip
                title={hasResults ? 'View results' : 'No results available'}
                placement="right"
              >
                <span>
                  <ListItemButton
                    onClick={handleResultsClick}
                    disabled={!hasResults}
                    sx={{
                      opacity: hasResults ? 1 : 0.5,
                      cursor: hasResults ? 'pointer' : 'not-allowed',
                    }}
                  >
                    <ListItemIcon>
                      <MapIcon />
                    </ListItemIcon>
                    <ListItemText primary="Results" />
                  </ListItemButton>
                </span>
              </Tooltip>
            </ListItem>

            <ListItem disablePadding>
              <ListItemButton onClick={handleSettingsClick}>
                <ListItemIcon>
                  <SettingsIcon />
                </ListItemIcon>
                <ListItemText primary="Settings" />
              </ListItemButton>
            </ListItem>
          </List>

          <Divider sx={{ my: 2 }} />

          {/* Theme Toggle in drawer */}
          <Box sx={{ px: 2, py: 1, display: 'flex', alignItems: 'center', gap: 2 }}>
            <Typography variant="body2">Theme</Typography>
            <ThemeToggle size="medium" />
          </Box>
        </Box>
      </Drawer>

      {/* Loading Overlay */}
      <LoadingOverlay
        open={switching}
        message="Closing project..."
      />

      {/* Modals */}
      <NewProjectWizardModal
        open={newProjectWizardOpen}
        onClose={() => setNewProjectWizardOpen(false)}
      />

      <OpenProjectModal
        open={openProjectModalOpen}
        onClose={() => setOpenProjectModalOpen(false)}
        currentProject={hasActiveProject ? activeProject : undefined}
      />
    </>
  );
}
