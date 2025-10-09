import {
    Home as HomeIcon,
    Menu as MenuIcon,
    Settings as SettingsIcon,
} from '@mui/icons-material';
import {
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
import TopAppBar from './TopAppBar';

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
  const navigate = useNavigate();

  const handleDrawerToggle = () => {
    setMobileOpen(!mobileOpen);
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

  const mobileDrawer = (
    <Box>
      <Toolbar>
        <Typography variant="h6" noWrap component="div" sx={{ flexGrow: 1 }}>
          Navigation
        </Typography>
        <IconButton
          onClick={() => setMobileOpen(false)}
          aria-label="Close navigation menu"
        >
          <MenuIcon />
        </IconButton>
      </Toolbar>

      <List>
        {navigationItems.map(item => (
          <ListItem key={item.id} disablePadding>
            <ListItemButton
              onClick={() => handleNavigationClick(item)}
              sx={{
                minHeight: 48,
                px: 2,
                py: 1,
              }}
              aria-label={`Navigate to ${item.label}`}
            >
              <ListItemIcon
                sx={{
                  minWidth: 0,
                  mr: 2,
                  fontSize: 20,
                }}
              >
                {item.icon}
              </ListItemIcon>
              <ListItemText primary={item.label} />
            </ListItemButton>
          </ListItem>
        ))}
      </List>
    </Box>
  );

  return (
    <Box sx={{ display: 'flex', flexDirection: 'column', minHeight: '100vh' }}>
      {/* Top App Bar */}
      <TopAppBar
        onMenuClick={handleDrawerToggle}
        showMenuButton={isMobile}
      />

      {/* Mobile Navigation Drawer */}
      <Drawer
        variant="temporary"
        open={mobileOpen}
        onClose={() => setMobileOpen(false)}
        ModalProps={{
          keepMounted: true, // Better open performance on mobile
        }}
        sx={{
          display: { xs: 'block', md: 'none' },
          '& .MuiDrawer-paper': {
            boxSizing: 'border-box',
            width: drawerWidth,
          },
        }}
      >
        {mobileDrawer}
      </Drawer>

      {/* Toolbar spacer to push content below fixed AppBar */}
      <Toolbar />

      {/* Main content */}
      <Box
        id="main-content"
        component="main"
        sx={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          px: { xs: 2, sm: 3 },
          py: 3,
          bgcolor: theme => theme.vars.palette.background.default,
        }}
      >
        <Outlet />
      </Box>
    </Box>
  );
}
