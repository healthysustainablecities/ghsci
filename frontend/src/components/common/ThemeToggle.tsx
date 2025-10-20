/**
 * Professional Theme Toggle Component
 *
 * Features:
 * - System/Light/Dark mode switching
 * - Smooth icon transitions
 * - Proper accessibility
 * - Keyboard navigation
 * - Tooltip with current mode
 */
import {
    Brightness6 as BrightnessIcon,
    DarkMode as DarkModeIcon,
    LightMode as LightModeIcon,
} from '@mui/icons-material';
import {
    IconButton,
    ListItemIcon,
    ListItemText,
    Menu,
    MenuItem,
    Tooltip,
    useColorScheme,
} from '@mui/material';
import React from 'react';

// Narrow to only the two supported modes in the UI
type SupportedMode = 'light' | 'dark';

interface ThemeToggleProps {
  /** Size of the toggle button */
  size?: 'small' | 'medium' | 'large';
  /** Position in layout (affects tooltip placement) */
  tooltipPlacement?: 'top' | 'bottom' | 'left' | 'right';
  /** Show as menu or cycle through modes */
  variant?: 'menu' | 'cycle';
}

interface ModeConfig {
  mode: SupportedMode;
  label: string;
  icon: React.ReactElement;
  description: string;
}

const modeConfigs: ModeConfig[] = [
  {
    mode: 'light',
    label: 'Light',
    icon: <LightModeIcon />,
    description: 'Light theme',
  },
  {
    mode: 'dark',
    label: 'Dark',
    icon: <DarkModeIcon />,
    description: 'Dark theme',
  },
];

export function ThemeToggle({
  size = 'medium',
  tooltipPlacement = 'bottom',
  variant = 'menu',
}: ThemeToggleProps) {
  const { mode, systemMode, setMode } = useColorScheme();
  const [anchorEl, setAnchorEl] = React.useState<null | HTMLElement>(null);
  const open = Boolean(anchorEl);
  const buttonRef = React.useRef<HTMLButtonElement | null>(null);

  // Get current mode configuration
  const effectiveMode: SupportedMode = (
    mode === 'system' ? (systemMode ?? 'light') : mode
  ) as SupportedMode;
  const currentModeConfig =
    modeConfigs.find(config => config.mode === effectiveMode) || modeConfigs[0];

  // If mode is 'system', resolve it once to a concrete mode and persist
  React.useEffect(() => {
    if (mode === 'system') {
      setMode(effectiveMode);
    }
  }, [mode, effectiveMode, setMode]);

  // Handle menu variant
  const handleClick = (event: React.MouseEvent<HTMLElement>) => {
    if (variant === 'menu') {
      setAnchorEl(event.currentTarget);
    } else {
      // Cycle through modes
      const currentIndex = modeConfigs.findIndex(
        config => config.mode === effectiveMode
      );
      const nextIndex = (currentIndex + 1) % modeConfigs.length;
      setMode(modeConfigs[nextIndex].mode as SupportedMode);
    }
  };

  const handleClose = () => {
    setAnchorEl(null);
  };

  const handleModeSelect = (selectedMode: SupportedMode) => {
    setMode(selectedMode);
    handleClose();
  };

  // Keyboard handler for accessibility
  const handleKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      // Forward to click handler via ref to keep types safe
      buttonRef.current?.click();
    }
  };

  const tooltipTitle =
    variant === 'menu'
      ? 'Change theme'
      : `Current: ${currentModeConfig.label} (click to cycle)`;

  return (
    <>
      <Tooltip title={tooltipTitle} placement={tooltipPlacement} arrow>
        <IconButton
          ref={buttonRef}
          onClick={handleClick}
          onKeyDown={handleKeyDown}
          size={size}
          aria-label={`Theme toggle. Current mode: ${currentModeConfig.label}`}
          aria-describedby={open ? 'theme-menu' : undefined}
          aria-expanded={open ? 'true' : undefined}
          aria-haspopup={variant === 'menu' ? 'true' : 'false'}
          sx={{
            transition: 'all 0.2s ease-in-out',
            '&:hover': {
              transform: 'scale(1.1)',
            },
            '&:focus-visible': {
              outline: '2px solid',
              outlineColor: 'primary.main',
              outlineOffset: '2px',
            },
          }}
        >
          {variant === 'cycle' ? currentModeConfig.icon : <BrightnessIcon />}
        </IconButton>
      </Tooltip>

      {variant === 'menu' && (
        <Menu
          id="theme-menu"
          anchorEl={anchorEl}
          open={open}
          onClose={handleClose}
          disablePortal={false}
          keepMounted={false}
          anchorOrigin={{
            vertical: 'bottom',
            horizontal: 'right',
          }}
          transformOrigin={{
            vertical: 'top',
            horizontal: 'right',
          }}
          sx={{
            '& .MuiPaper-root': {
              minWidth: 160,
              borderRadius: 2,
              mt: 1,
              boxShadow:
                '0px 8px 16px rgba(0, 0, 0, 0.14), 0px 0px 2px rgba(0, 0, 0, 0.12)',
            },
          }}
        >
          {modeConfigs.map(config => (
            <MenuItem
              key={config.mode}
              selected={effectiveMode === config.mode}
              onClick={() => handleModeSelect(config.mode)}
              sx={{
                minHeight: 48,
                '&.Mui-selected': {
                  backgroundColor: 'action.selected',
                  '&:hover': {
                    backgroundColor: 'action.hover',
                  },
                },
              }}
            >
              <ListItemIcon
                sx={{
                  minWidth: 40,
                  color:
                    effectiveMode === config.mode
                      ? 'primary.main'
                      : 'text.secondary',
                }}
              >
                {config.icon}
              </ListItemIcon>
              <ListItemText
                primary={config.label}
                secondary={config.description}
                primaryTypographyProps={{
                  fontWeight: effectiveMode === config.mode ? 600 : 400,
                }}
              />
            </MenuItem>
          ))}
        </Menu>
      )}
    </>
  );
};

/**
 * Simplified theme toggle for compact layouts
 */
export function CompactThemeToggle({
  size = 'small',
}: Pick<ThemeToggleProps, 'size'>) {
  return <ThemeToggle size={size} variant="cycle" tooltipPlacement="left" />;
};

export default ThemeToggle;
