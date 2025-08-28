import React, { useState } from 'react';
import {
  Box,
  CssBaseline,
  Drawer,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListItemIcon,
  ListItemText,
  Toolbar,
  useTheme,
  useMediaQuery,
} from '@mui/material';
import {
  ChevronLeft as ChevronLeftIcon,
  ChevronRight as ChevronRightIcon,
  Home as HomeIcon,
  Settings as SettingsIcon,
  Map as MapIcon,
} from '@mui/icons-material';


import { Outlet, useNavigate } from 'react-router-dom';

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
  { id: 'results-map', label: 'Results Map', icon: <MapIcon />, path: '/results-map' },
  { id: 'settings', label: 'Settings', icon: <SettingsIcon />, path: '/settings' },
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
          justifyContent: drawerOpen ? 'flex-end' : 'center',
          px: 2,
          minHeight: 64,
          minWidth: drawerOpen ? 'auto' : '64px',
        }}
      >
        {!isMobile && (
          <IconButton onClick={handleDrawerToggle}>
            {drawerOpen ? <ChevronLeftIcon /> : <ChevronRightIcon />}
          </IconButton>
        )}
      </Toolbar>
      
      <List>
        {navigationItems.map((item) => (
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
    </Box>
  );

  return (
    <Box sx={{ display: 'flex', width: '100%' }}>
      <CssBaseline />
      
      {/* Navigation Drawer */}
      <Box
        component="nav"
        sx={{ width: { md: drawerOpen ? drawerWidth : '64px' }, flexShrink: { md: 0 } }}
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
        component="main"
        sx={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          width: `calc(100% - ${drawerOpen ? drawerWidth : 64}px)`,
          transition: theme.transitions.create(['margin', 'width'], {
            easing: theme.transitions.easing.sharp,
            duration: theme.transitions.duration.leavingScreen,
          }),
          p: 3, // Container padding
          maxWidth: '100%',
        }}
      >
        <Outlet />
      </Box>
    </Box>
  );
}
