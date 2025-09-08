/**
 * Accessibility Integration Example
 * Demonstrates how to properly integrate accessibility utilities in components
 */

import {
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  List,
  ListItem,
  ListItemButton,
  ListItemText,
  MenuItem,
  Select,
  TextField,
  Typography,
} from '@mui/material';
import React, { useState } from 'react';
import {
  useAccessibilityPreferences,
  useAriaState,
  useArrowNavigation,
  useFocusTrap,
  useId,
  useScreenReaderAnnouncement,
} from '../../hooks/useAccessibility';

// Example 1: Accessible Dialog with Focus Trap
interface AccessibleDialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  children: React.ReactNode;
}

export function AccessibleDialog({
  open,
  onClose,
  title,
  children,
}: AccessibleDialogProps) {
  const focusTrapRef = useFocusTrap(open);
  const announce = useScreenReaderAnnouncement();
  const titleId = useId('dialog-title');
  const descriptionId = useId('dialog-description');

  const handleClose = () => {
    announce('Dialog closed', 'polite');
    onClose();
  };

  return (
    <Dialog
      open={open}
      onClose={handleClose}
      ref={focusTrapRef as React.Ref<HTMLDivElement>}
      aria-labelledby={titleId}
      aria-describedby={descriptionId}
      maxWidth="sm"
      fullWidth
    >
      <DialogTitle id={titleId}>{title}</DialogTitle>
      <DialogContent id={descriptionId}>{children}</DialogContent>
      <DialogActions>
        <Button onClick={handleClose} autoFocus>
          Close
        </Button>
      </DialogActions>
    </Dialog>
  );
}

// Example 2: Accessible Navigation List with Arrow Keys
interface NavItem {
  id: string;
  label: string;
  onClick: () => void;
}

interface AccessibleNavigationProps {
  items: NavItem[];
  orientation?: 'horizontal' | 'vertical';
}

export function AccessibleNavigation({
  items,
  orientation = 'vertical',
}: AccessibleNavigationProps) {
  const { currentIndex, setCurrentIndex, registerItem, handleKeyDown } =
    useArrowNavigation<HTMLDivElement>(orientation);
  const announce = useScreenReaderAnnouncement();
  const accessibilityPrefs = useAccessibilityPreferences();

  const handleItemClick = (item: NavItem, index: number) => {
    setCurrentIndex(index);
    announce(`Navigated to ${item.label}`, 'polite');
    item.onClick();
  };

  const handleListKeyDown = (event: React.KeyboardEvent<HTMLUListElement>) => {
    handleKeyDown(event.nativeEvent);
  };

  return (
    <List
      onKeyDown={handleListKeyDown}
      role="navigation"
      aria-label="Main navigation"
      sx={{
        // Respect reduced motion preference
        '& .MuiListItemButton-root': {
          transition: accessibilityPrefs.reducedMotion
            ? 'none'
            : 'background-color 0.2s ease-in-out',
        },
      }}
    >
      {items.map((item, index) => (
        <ListItem key={item.id} disablePadding>
          <ListItemButton
            ref={el => registerItem(el, index)}
            onClick={() => handleItemClick(item, index)}
            onFocus={() => setCurrentIndex(index)}
            aria-current={currentIndex === index ? 'page' : undefined}
            sx={{
              backgroundColor:
                currentIndex === index ? 'action.selected' : 'transparent',
            }}
          >
            <ListItemText primary={item.label} />
          </ListItemButton>
        </ListItem>
      ))}
    </List>
  );
}

// Example 3: Accessible Form with Enhanced Feedback
export function AccessibleForm() {
  const [formData, setFormData] = useState({ name: '', category: '' });
  const [errors, setErrors] = useState<{ [key: string]: string }>({});
  const announce = useScreenReaderAnnouncement();
  const nameId = useId('name-field');
  const categoryId = useId('category-field');
  const { expanded, toggleExpanded, ariaProps } = useAriaState(false);

  const validateForm = () => {
    const newErrors: { [key: string]: string } = {};

    if (!formData.name.trim()) {
      newErrors.name = 'Name is required';
    }
    if (!formData.category) {
      newErrors.category = 'Category is required';
    }

    setErrors(newErrors);

    const errorCount = Object.keys(newErrors).length;
    if (errorCount > 0) {
      announce(
        `Form validation failed. ${errorCount} error${errorCount > 1 ? 's' : ''} found.`,
        'assertive'
      );
    } else {
      announce('Form validation successful.', 'polite');
    }

    return errorCount === 0;
  };

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (validateForm()) {
      announce('Form submitted successfully', 'polite');
      // Handle form submission
    }
  };

  return (
    <Box
      component="form"
      onSubmit={handleSubmit}
      sx={{ maxWidth: 400, mx: 'auto', p: 2 }}
    >
      <Typography variant="h5" component="h2" gutterBottom>
        Accessible Form Example
      </Typography>

      <TextField
        id={nameId}
        label="Name"
        value={formData.name}
        onChange={e => setFormData({ ...formData, name: e.target.value })}
        error={!!errors.name}
        helperText={errors.name}
        fullWidth
        margin="normal"
        required
        aria-describedby={errors.name ? `${nameId}-error` : undefined}
      />

      <FormControl fullWidth margin="normal" error={!!errors.category}>
        <InputLabel id={`${categoryId}-label`}>Category *</InputLabel>
        <Select
          labelId={`${categoryId}-label`}
          id={categoryId}
          value={formData.category}
          onChange={e => setFormData({ ...formData, category: e.target.value })}
          label="Category *"
          aria-describedby={errors.category ? `${categoryId}-error` : undefined}
        >
          <MenuItem value="">
            <em>Select a category</em>
          </MenuItem>
          <MenuItem value="category1">Category 1</MenuItem>
          <MenuItem value="category2">Category 2</MenuItem>
          <MenuItem value="category3">Category 3</MenuItem>
        </Select>
        {errors.category && (
          <Typography
            id={`${categoryId}-error`}
            variant="caption"
            color="error"
            sx={{ mt: 0.5, ml: 1.75 }}
          >
            {errors.category}
          </Typography>
        )}
      </FormControl>

      {/* Expandable section example */}
      <Box sx={{ mt: 2 }}>
        <Button
          onClick={toggleExpanded}
          {...ariaProps}
          aria-controls="advanced-options"
        >
          {expanded ? 'Hide' : 'Show'} Advanced Options
        </Button>

        {expanded && (
          <Box
            id="advanced-options"
            sx={{ mt: 1, p: 2, border: 1, borderColor: 'divider' }}
          >
            <Typography variant="body2">
              Additional form options would go here...
            </Typography>
          </Box>
        )}
      </Box>

      <Button type="submit" variant="contained" fullWidth sx={{ mt: 3 }}>
        Submit Form
      </Button>
    </Box>
  );
}

// Example 4: Accessibility Preferences Display
export function AccessibilityPreferencesDisplay() {
  const preferences = useAccessibilityPreferences();

  return (
    <Box sx={{ p: 2, border: 1, borderColor: 'divider', borderRadius: 1 }}>
      <Typography variant="h6" gutterBottom>
        User Accessibility Preferences
      </Typography>

      <Typography variant="body2" component="dl">
        <Box component="dt" sx={{ fontWeight: 'bold', display: 'inline' }}>
          Reduced Motion:
        </Box>{' '}
        <Box component="dd" sx={{ display: 'inline', ml: 1 }}>
          {preferences.reducedMotion ? 'Enabled' : 'Disabled'}
        </Box>
        <br />
        <Box component="dt" sx={{ fontWeight: 'bold', display: 'inline' }}>
          High Contrast:
        </Box>{' '}
        <Box component="dd" sx={{ display: 'inline', ml: 1 }}>
          {preferences.highContrast ? 'Enabled' : 'Disabled'}
        </Box>
        <br />
        <Box component="dt" sx={{ fontWeight: 'bold', display: 'inline' }}>
          Preferred Color Scheme:
        </Box>{' '}
        <Box
          component="dd"
          sx={{ display: 'inline', ml: 1, textTransform: 'capitalize' }}
        >
          {preferences.colorScheme}
        </Box>
      </Typography>
    </Box>
  );
}

// Demo Component that showcases all examples
export default function AccessibilityDemo() {
  const [dialogOpen, setDialogOpen] = useState(false);
  const announce = useScreenReaderAnnouncement();

  const navItems: NavItem[] = [
    { id: 'home', label: 'Home', onClick: () => announce('Home selected') },
    { id: 'about', label: 'About', onClick: () => announce('About selected') },
    {
      id: 'contact',
      label: 'Contact',
      onClick: () => announce('Contact selected'),
    },
  ];

  return (
    <Box sx={{ p: 3, maxWidth: 800, mx: 'auto' }}>
      <Typography variant="h4" component="h1" gutterBottom>
        Accessibility Integration Examples
      </Typography>

      <Typography variant="body1" paragraph>
        This page demonstrates how to properly integrate accessibility utilities
        into React components for better user experience.
      </Typography>

      {/* Example 1: Dialog */}
      <Box sx={{ mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          1. Accessible Dialog with Focus Trap
        </Typography>
        <Button variant="outlined" onClick={() => setDialogOpen(true)}>
          Open Dialog
        </Button>

        <AccessibleDialog
          open={dialogOpen}
          onClose={() => setDialogOpen(false)}
          title="Example Dialog"
        >
          <Typography>
            This dialog demonstrates focus trapping and proper ARIA attributes.
            Try pressing Tab to navigate through focusable elements - focus will
            stay within the dialog. Press Escape to close.
          </Typography>
        </AccessibleDialog>
      </Box>

      {/* Example 2: Navigation */}
      <Box sx={{ mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          2. Keyboard Navigation with Arrow Keys
        </Typography>
        <Typography variant="body2" paragraph>
          Use arrow keys to navigate through the list below:
        </Typography>
        <AccessibleNavigation items={navItems} />
      </Box>

      {/* Example 3: Form */}
      <Box sx={{ mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          3. Accessible Form with Enhanced Feedback
        </Typography>
        <AccessibleForm />
      </Box>

      {/* Example 4: Preferences */}
      <Box sx={{ mb: 4 }}>
        <Typography variant="h5" component="h2" gutterBottom>
          4. User Accessibility Preferences
        </Typography>
        <AccessibilityPreferencesDisplay />
      </Box>
    </Box>
  );
}
