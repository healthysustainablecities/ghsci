import {
  ChevronLeft as ChevronLeftIcon,
  ChevronRight as ChevronRightIcon,
  Home as HomeIcon,
  Menu as MenuIcon,
  Settings as SettingsIcon,
} from '@mui/icons-material';
import {
  AppBar,
  Box,
  Drawer,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Toolbar,
  Typography,
  useMediaQuery,
  useTheme,
} from '@mui/material';
import React, { useState } from 'react';

import { Outlet, useNavigate } from 'react-router-dom';
import { ThemeToggle } from '../common/ThemeToggle';

export interface NavigationItem {
  id: string;
  label: string;
  icon: React.ReactNode;
  path: string;
}

export interface DashboardLayoutProps {
  navigationItems?: NavigationItem[];
  drawerWidth?: number;
  onNavigationChange?: (item: NavigationItem) => void;
}

const defaultNavigationItems: NavigationItem[] = [
  { id: 'home', label: 'Home', icon: <HomeIcon />, path: '/' },
  {
    id: 'settings',
    label: 'Settings',
    icon: <SettingsIcon />,
    path: '/settings',
  },
];

export default function DashboardLayout({
  navigationItems = defaultNavigationItems,
  drawerWidth = 240,
  onNavigationChange,
}: DashboardLayoutProps) {
  const theme = useTheme();
  const isMobile = useMediaQuery(theme.breakpoints.down('md'));
  const [mobileOpen, setMobileOpen] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const navigate = useNavigate();

  const handleDrawerToggle = () => {
    if (isMobile) {
      setMobileOpen(!mobileOpen);
    } else {
      setDrawerOpen(!drawerOpen);
    }
  };

  const handleNavigationClick = (item: NavigationItem) => {
    if (onNavigationChange) {
      onNavigationChange(item);
    }
    if (isMobile) {
      setMobileOpen(false);
    }
    navigate(item.path);
  };

  const drawer = (
    <Box>
      <Toolbar
        sx={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: drawerOpen ? 'space-between' : 'center',
          px: 2,
          minHeight: 64,
          minWidth: drawerOpen ? 'auto' : '64px',
        }}
      >
        {drawerOpen && (
          <Typography variant="h6" noWrap component="div" sx={{ flexGrow: 1 }}>
            GHSCI
          </Typography>
        )}
        {!isMobile && (
          <IconButton
            onClick={handleDrawerToggle}
            aria-label={
              drawerOpen ? 'Collapse navigation' : 'Expand navigation'
            }
            size="small"
          >
            {drawerOpen ? <ChevronLeftIcon /> : <ChevronRightIcon />}
          </IconButton>
        )}
      </Toolbar>

      <List>
        {navigationItems.map(item => (
          <ListItem key={item.id} disablePadding>
            <ListItemButton
              onClick={() => handleNavigationClick(item)}
              sx={{
                minHeight: 48,
                px: drawerOpen ? 2 : 1,
                py: 1,
                justifyContent: drawerOpen ? 'flex-start' : 'center',
                minWidth: drawerOpen ? 'auto' : '64px',
              }}
              aria-label={`Navigate to ${item.label}`}
            >
              <ListItemIcon
                sx={{
                  minWidth: 0,
                  mr: drawerOpen ? 2 : 0,
                  fontSize: 20,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  width: drawerOpen ? 'auto' : '100%',
                }}
              >
                {item.icon}
              </ListItemIcon>
              <ListItemText
                primary={item.label}
                sx={{
                  opacity: drawerOpen ? 1 : 0,
                  transition: 'opacity 0.2s ease-in-out',
                }}
              />
            </ListItemButton>
          </ListItem>
        ))}
      </List>

      {/* Theme toggle at bottom of drawer */}
      <Box
        sx={{
          mt: 'auto',
          p: 1,
          display: 'flex',
          justifyContent: drawerOpen ? 'flex-end' : 'center',
          borderTop: 1,
          borderColor: 'divider',
        }}
      >
        <ThemeToggle
          size={drawerOpen ? 'medium' : 'small'}
          tooltipPlacement={drawerOpen ? 'top' : 'right'}
        />
      </Box>
    </Box>
  );

  return (
    <Box sx={{ display: 'flex', width: '100%' }}>
      {/* Mobile AppBar */}
      <AppBar
        position="fixed"
        sx={{
          display: { xs: 'block', md: 'none' },
          zIndex: theme => theme.zIndex.drawer + 1,
        }}
      >
        <Toolbar>
          <IconButton
            edge="start"
            onClick={() => setMobileOpen(!mobileOpen)}
            aria-label="Open navigation menu"
            sx={{ mr: 2, color: 'inherit' }}
          >
            <MenuIcon />
          </IconButton>

          <Typography variant="h6" noWrap component="div" sx={{ flexGrow: 1 }}>
            GHSCI
          </Typography>

          <ThemeToggle size="small" />
        </Toolbar>
      </AppBar>

      {/* Navigation Drawer */}
      <Box
        component="nav"
        sx={{
          width: { md: drawerOpen ? drawerWidth : '64px' },
          flexShrink: { md: 0 },
        }}
        aria-label="navigation"
      >
        {/* Mobile drawer */}
        <Drawer
          variant="temporary"
          open={mobileOpen}
          onClose={() => setMobileOpen(false)}
          ModalProps={{
            keepMounted: true,
          }}
          sx={{
            display: { xs: 'block', md: 'none' },
            '& .MuiDrawer-paper': {
              boxSizing: 'border-box',
              width: drawerWidth,
              borderRadius: 0,
            },
          }}
        >
          {drawer}
        </Drawer>

        {/* Desktop drawer */}
        <Drawer
          variant="permanent"
          sx={{
            display: { xs: 'none', md: 'block' },
            '& .MuiDrawer-paper': {
              boxSizing: 'border-box',
              width: drawerOpen ? drawerWidth : '64px',
              minWidth: drawerOpen ? drawerWidth : '64px',
              overflowX: 'hidden',
              borderRadius: 0,
              transition: theme.transitions.create('width', {
                easing: theme.transitions.easing.sharp,
                duration: theme.transitions.duration.enteringScreen,
              }),
            },
          }}
          open={drawerOpen}
        >
          {drawer}
        </Drawer>
      </Box>

      {/* Main content */}
      <Box
        id="main-content"
        component="main"
        sx={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          p: 3,
          minHeight: '100vh',
          bgcolor: theme => theme.vars.palette.background.default,
        }}
      >
        <Outlet />
      </Box>
    </Box>
  );
}
