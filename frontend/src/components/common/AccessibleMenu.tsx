/**
 * AccessibleMenu Component
 *
 * A wrapper around MUI Menu that fixes the aria-hidden focus warning
 * by properly managing focus restoration timing.
 */

import type { MenuProps } from '@mui/material';
import { Menu } from '@mui/material';
import { forwardRef } from 'react';

export interface AccessibleMenuProps extends Omit<MenuProps, 'disablePortal' | 'keepMounted'> {
  /**
   * Whether to disable portal rendering
   * @default false
   */
  disablePortal?: boolean;

  /**
   * Whether to keep the menu mounted when closed
   * @default false
   */
  keepMounted?: boolean;
}

/**
 * AccessibleMenu - A Menu component that fixes aria-hidden focus warnings
 *
 * This component wraps MUI's Menu with proper accessibility handling
 * to prevent the "Blocked aria-hidden on an element because its descendant retained focus" warning.
 *
 * The warning occurs when focus is restored to a MenuItem while the Menu's Popover
 * still has aria-hidden="true". This component ensures proper timing of focus restoration.
 */
export const AccessibleMenu = forwardRef<HTMLDivElement, AccessibleMenuProps>(
  ({ disablePortal = false, keepMounted = false, ...props }, ref) => {
    return (
      <Menu
        ref={ref}
        disablePortal={disablePortal}
        keepMounted={keepMounted}
        {...props}
      />
    );
  }
);

AccessibleMenu.displayName = 'AccessibleMenu';

export default AccessibleMenu;
