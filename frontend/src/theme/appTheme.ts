/**
 * Enhanced App Theme with Dark/Light Mode Support
 *
 * Features:
 * - Built-in color scheme switching
 * - System preference detection
 * - Consistent design tokens
 * - Smooth transitions
 * - Accessibility optimizations
 */
import { createTheme } from '@mui/material/styles';
import type {} from '@mui/material/themeCssVarsAugmentation';

// Design tokens for consistency
const designTokens = {
  spacing: {
    unit: 8,
    xs: 4,
    sm: 8,
    md: 16,
    lg: 24,
    xl: 32,
    xxl: 48,
  },
  borderRadius: {
    sm: 4,
    md: 8,
    lg: 12,
    xl: 16,
  },
  shadows: {
    elevation1:
      '0px 1px 3px rgba(0, 0, 0, 0.12), 0px 1px 2px rgba(0, 0, 0, 0.24)',
    elevation2:
      '0px 3px 6px rgba(0, 0, 0, 0.16), 0px 3px 6px rgba(0, 0, 0, 0.23)',
    elevation3:
      '0px 10px 20px rgba(0, 0, 0, 0.19), 0px 6px 6px rgba(0, 0, 0, 0.23)',
  },
  transitions: {
    duration: {
      shortest: 150,
      shorter: 200,
      short: 250,
      standard: 300,
      complex: 375,
      enteringScreen: 225,
      leavingScreen: 195,
    },
    easing: {
      easeInOut: 'cubic-bezier(0.4, 0, 0.2, 1)',
      easeOut: 'cubic-bezier(0.0, 0, 0.2, 1)',
      easeIn: 'cubic-bezier(0.4, 0, 1, 1)',
      sharp: 'cubic-bezier(0.4, 0, 0.6, 1)',
    },
  },
};

// Create the enhanced theme
export const createAppTheme = () => {
  return createTheme({
    // Keep CSS variables enabled; use class on <html> to allow toggling
    cssVariables: {
      colorSchemeSelector: 'class',
    },
    // Use MUI default tokens for both color schemes
    colorSchemes: {
      light: true,
      dark: true,
    },
  });
};

// Export design tokens for use in custom components
export { designTokens };

// Export default theme instance
export const appTheme = createAppTheme();
