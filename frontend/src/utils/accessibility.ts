/**
 * Accessibility Utilities
 *
 * Utilities for improving accessibility including ARIA labels,
 * roles, keyboard navigation, and screen reader support.
 */

// ============================================================================
// ARIA Utilities
// ============================================================================

export interface AriaProps {
  'aria-label'?: string;
  'aria-labelledby'?: string;
  'aria-describedby'?: string;
  'aria-expanded'?: boolean;
  'aria-selected'?: boolean;
  'aria-checked'?: boolean;
  'aria-disabled'?: boolean;
  'aria-hidden'?: boolean;
  'aria-live'?: 'off' | 'polite' | 'assertive';
  'aria-atomic'?: boolean;
  'aria-busy'?: boolean;
  'aria-controls'?: string;
  'aria-current'?: boolean | 'page' | 'step' | 'location' | 'date' | 'time';
  'aria-haspopup'?: boolean | 'menu' | 'listbox' | 'tree' | 'grid' | 'dialog';
  'aria-level'?: number;
  'aria-orientation'?: 'horizontal' | 'vertical';
  'aria-posinset'?: number;
  'aria-setsize'?: number;
  'aria-sort'?: 'none' | 'ascending' | 'descending' | 'other';
  'aria-valuemin'?: number;
  'aria-valuemax'?: number;
  'aria-valuenow'?: number;
  'aria-valuetext'?: string;
  role?: string;
}

/**
 * Generate ARIA props for common UI patterns
 */
export function generateAriaProps(options: {
  label?: string;
  description?: string;
  expanded?: boolean;
  selected?: boolean;
  checked?: boolean;
  disabled?: boolean;
  hidden?: boolean;
  live?: 'off' | 'polite' | 'assertive';
  controls?: string;
  current?: boolean | 'page' | 'step' | 'location' | 'date' | 'time';
  haspopup?: boolean | 'menu' | 'listbox' | 'tree' | 'grid' | 'dialog';
  level?: number;
  orientation?: 'horizontal' | 'vertical';
  posinset?: number;
  setsize?: number;
  sort?: 'none' | 'ascending' | 'descending' | 'other';
  valuemin?: number;
  valuemax?: number;
  valuenow?: number;
  valuetext?: string;
  role?: string;
}): AriaProps {
  const props: AriaProps = {};

  if (options.label) props['aria-label'] = options.label;
  if (options.description) props['aria-describedby'] = options.description;
  if (options.expanded !== undefined) props['aria-expanded'] = options.expanded;
  if (options.selected !== undefined) props['aria-selected'] = options.selected;
  if (options.checked !== undefined) props['aria-checked'] = options.checked;
  if (options.disabled !== undefined) props['aria-disabled'] = options.disabled;
  if (options.hidden !== undefined) props['aria-hidden'] = options.hidden;
  if (options.live) props['aria-live'] = options.live;
  if (options.controls) props['aria-controls'] = options.controls;
  if (options.current !== undefined) props['aria-current'] = options.current;
  if (options.haspopup !== undefined) props['aria-haspopup'] = options.haspopup;
  if (options.level !== undefined) props['aria-level'] = options.level;
  if (options.orientation) props['aria-orientation'] = options.orientation;
  if (options.posinset !== undefined) props['aria-posinset'] = options.posinset;
  if (options.setsize !== undefined) props['aria-setsize'] = options.setsize;
  if (options.sort) props['aria-sort'] = options.sort;
  if (options.valuemin !== undefined) props['aria-valuemin'] = options.valuemin;
  if (options.valuemax !== undefined) props['aria-valuemax'] = options.valuemax;
  if (options.valuenow !== undefined) props['aria-valuenow'] = options.valuenow;
  if (options.valuetext) props['aria-valuetext'] = options.valuetext;
  if (options.role) props.role = options.role;

  return props;
}

// ============================================================================
// Keyboard Navigation Utilities
// ============================================================================

export interface KeyboardHandler {
  key: string;
  handler: (event: KeyboardEvent) => void;
  preventDefault?: boolean;
  stopPropagation?: boolean;
}

/**
 * Create keyboard event handler
 */
export function createKeyboardHandler(handlers: KeyboardHandler[]) {
  return (event: KeyboardEvent) => {
    const handler = handlers.find(h => h.key === event.key);
    if (handler) {
      if (handler.preventDefault) {
        event.preventDefault();
      }
      if (handler.stopPropagation) {
        event.stopPropagation();
      }
      handler.handler(event);
    }
  };
}

/**
 * Common keyboard navigation patterns
 */
export const KEYBOARD_NAVIGATION = {
  // Arrow keys
  ARROW_UP: 'ArrowUp',
  ARROW_DOWN: 'ArrowDown',
  ARROW_LEFT: 'ArrowLeft',
  ARROW_RIGHT: 'ArrowRight',

  // Action keys
  ENTER: 'Enter',
  SPACE: ' ',
  ESCAPE: 'Escape',
  TAB: 'Tab',

  // Navigation keys
  HOME: 'Home',
  END: 'End',
  PAGE_UP: 'PageUp',
  PAGE_DOWN: 'PageDown',

  // Function keys
  F1: 'F1',
  F2: 'F2',
  F3: 'F3',
  F4: 'F4',
  F5: 'F5',
  F6: 'F6',
  F7: 'F7',
  F8: 'F8',
  F9: 'F9',
  F10: 'F10',
  F11: 'F11',
  F12: 'F12',
} as const;

/**
 * Check if a key combination is pressed
 */
export function isKeyCombination(
  event: KeyboardEvent,
  key: string,
  modifiers: {
    ctrl?: boolean;
    alt?: boolean;
    shift?: boolean;
    meta?: boolean;
  } = {}
): boolean {
  const { ctrl = false, alt = false, shift = false, meta = false } = modifiers;

  return (
    event.key === key &&
    event.ctrlKey === ctrl &&
    event.altKey === alt &&
    event.shiftKey === shift &&
    event.metaKey === meta
  );
}

/**
 * Common keyboard shortcuts
 */
export const KEYBOARD_SHORTCUTS = {
  // Navigation
  GO_HOME: { key: 'h', modifiers: { ctrl: true } },
  GO_BACK: { key: 'ArrowLeft', modifiers: { alt: true } },
  GO_FORWARD: { key: 'ArrowRight', modifiers: { alt: true } },

  // Actions
  SAVE: { key: 's', modifiers: { ctrl: true } },
  COPY: { key: 'c', modifiers: { ctrl: true } },
  PASTE: { key: 'v', modifiers: { ctrl: true } },
  CUT: { key: 'x', modifiers: { ctrl: true } },
  UNDO: { key: 'z', modifiers: { ctrl: true } },
  REDO: { key: 'y', modifiers: { ctrl: true } },

  // Search
  SEARCH: { key: 'f', modifiers: { ctrl: true } },
  FIND_NEXT: { key: 'g', modifiers: { ctrl: true } },
  FIND_PREVIOUS: { key: 'g', modifiers: { ctrl: true, shift: true } },

  // Accessibility
  SKIP_TO_CONTENT: { key: 'Tab', modifiers: {} },
  FOCUS_MENU: { key: 'm', modifiers: { alt: true } },
  FOCUS_MAIN: { key: '1', modifiers: { alt: true } },
  FOCUS_NAVIGATION: { key: '2', modifiers: { alt: true } },
} as const;

// ============================================================================
// Focus Management
// ============================================================================

/**
 * Focus management utilities
 */
export class FocusManager {
  private static focusHistory: HTMLElement[] = [];
  private static maxHistorySize = 10;

  /**
   * Focus an element and add to history
   */
  static focus(element: HTMLElement | null): void {
    if (!element) return;

    element.focus();
    this.addToHistory(element);
  }

  /**
   * Focus the previous element in history
   */
  static focusPrevious(): void {
    const previous = this.focusHistory[this.focusHistory.length - 2];
    if (previous) {
      previous.focus();
      this.focusHistory.pop();
    }
  }

  /**
   * Focus the first focusable element in a container
   */
  static focusFirst(container: HTMLElement): void {
    const focusable = this.getFocusableElements(container);
    if (focusable.length > 0) {
      this.focus(focusable[0]);
    }
  }

  /**
   * Focus the last focusable element in a container
   */
  static focusLast(container: HTMLElement): void {
    const focusable = this.getFocusableElements(container);
    if (focusable.length > 0) {
      this.focus(focusable[focusable.length - 1]);
    }
  }

  /**
   * Focus the next focusable element
   */
  static focusNext(current: HTMLElement): void {
    const allFocusable = this.getAllFocusableElements();
    const currentIndex = allFocusable.indexOf(current);

    if (currentIndex !== -1 && currentIndex < allFocusable.length - 1) {
      this.focus(allFocusable[currentIndex + 1]);
    }
  }

  /**
   * Focus the previous focusable element
   */
  static focusPreviousElement(current: HTMLElement): void {
    const allFocusable = this.getAllFocusableElements();
    const currentIndex = allFocusable.indexOf(current);

    if (currentIndex > 0) {
      this.focus(allFocusable[currentIndex - 1]);
    }
  }

  /**
   * Trap focus within a container
   */
  static trapFocus(container: HTMLElement): () => void {
    const focusable = this.getFocusableElements(container);
    if (focusable.length === 0) return () => {};

    const first = focusable[0];
    const last = focusable[focusable.length - 1];

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Tab') {
        if (event.shiftKey) {
          if (document.activeElement === first) {
            event.preventDefault();
            last.focus();
          }
        } else {
          if (document.activeElement === last) {
            event.preventDefault();
            first.focus();
          }
        }
      }
    };

    container.addEventListener('keydown', handleKeyDown);
    first.focus();

    return () => {
      container.removeEventListener('keydown', handleKeyDown);
    };
  }

  /**
   * Get focusable elements in a container
   */
  private static getFocusableElements(container: HTMLElement): HTMLElement[] {
    const selector = [
      'a[href]',
      'button:not([disabled])',
      'input:not([disabled])',
      'select:not([disabled])',
      'textarea:not([disabled])',
      '[tabindex]:not([tabindex="-1"])',
      '[contenteditable="true"]',
    ].join(', ');

    return Array.from(container.querySelectorAll(selector)) as HTMLElement[];
  }

  /**
   * Get all focusable elements in the document
   */
  private static getAllFocusableElements(): HTMLElement[] {
    return this.getFocusableElements(document.body);
  }

  /**
   * Add element to focus history
   */
  private static addToHistory(element: HTMLElement): void {
    // Remove if already in history
    const index = this.focusHistory.indexOf(element);
    if (index !== -1) {
      this.focusHistory.splice(index, 1);
    }

    // Add to end
    this.focusHistory.push(element);

    // Limit history size
    if (this.focusHistory.length > this.maxHistorySize) {
      this.focusHistory.shift();
    }
  }
}

// ============================================================================
// Screen Reader Utilities
// ============================================================================

/**
 * Announce text to screen readers
 */
export function announceToScreenReader(
  message: string,
  priority: 'polite' | 'assertive' = 'polite'
): void {
  const announcement = document.createElement('div');
  announcement.setAttribute('aria-live', priority);
  announcement.setAttribute('aria-atomic', 'true');
  announcement.className = 'sr-only';
  announcement.textContent = message;

  document.body.appendChild(announcement);

  // Remove after announcement
  setTimeout(() => {
    document.body.removeChild(announcement);
  }, 1000);
}

/**
 * Create screen reader only text
 */
export function createScreenReaderText(text: string): HTMLElement {
  const element = document.createElement('span');
  element.className = 'sr-only';
  element.textContent = text;
  return element;
}

/**
 * Check if screen reader is active
 */
export function isScreenReaderActive(): boolean {
  // This is a heuristic - not 100% reliable
  return (
    window.speechSynthesis !== undefined ||
    navigator.userAgent.includes('NVDA') ||
    navigator.userAgent.includes('JAWS') ||
    navigator.userAgent.includes('VoiceOver')
  );
}

// ============================================================================
// Color Contrast Utilities
// ============================================================================

/**
 * Calculate relative luminance of a color
 */
export function getRelativeLuminance(color: string): number {
  const rgb = hexToRgb(color);
  if (!rgb) return 0;

  const { r, g, b } = rgb;
  const [rs, gs, bs] = [r, g, b].map(c => {
    c = c / 255;
    return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
  });

  return 0.2126 * rs + 0.7152 * gs + 0.0722 * bs;
}

/**
 * Calculate contrast ratio between two colors
 */
export function getContrastRatio(color1: string, color2: string): number {
  const l1 = getRelativeLuminance(color1);
  const l2 = getRelativeLuminance(color2);
  const lighter = Math.max(l1, l2);
  const darker = Math.min(l1, l2);
  return (lighter + 0.05) / (darker + 0.05);
}

/**
 * Check if contrast ratio meets WCAG standards
 */
export function meetsContrastRatio(
  color1: string,
  color2: string,
  level: 'AA' | 'AAA' = 'AA',
  size: 'normal' | 'large' = 'normal'
): boolean {
  const ratio = getContrastRatio(color1, color2);

  if (level === 'AAA') {
    return size === 'large' ? ratio >= 4.5 : ratio >= 7;
  } else {
    return size === 'large' ? ratio >= 3 : ratio >= 4.5;
  }
}

/**
 * Convert hex color to RGB
 */
function hexToRgb(hex: string): { r: number; g: number; b: number } | null {
  const result = /^#?([a-f\d]{2})([a-f\d]{2})([a-f\d]{2})$/i.exec(hex);
  return result
    ? {
        r: parseInt(result[1], 16),
        g: parseInt(result[2], 16),
        b: parseInt(result[3], 16),
      }
    : null;
}

// ============================================================================
// Accessibility Testing Utilities
// ============================================================================

/**
 * Check if element has proper ARIA attributes
 */
export function hasProperAriaAttributes(element: HTMLElement): boolean {
  const role = element.getAttribute('role');
  const label = element.getAttribute('aria-label');
  const labelledBy = element.getAttribute('aria-labelledby');
  const hasText = element.textContent?.trim().length > 0;

  // Interactive elements need labels
  if (['button', 'link', 'menuitem', 'tab', 'option'].includes(role || '')) {
    return !!(label || labelledBy || hasText);
  }

  return true;
}

/**
 * Check if element is keyboard accessible
 */
export function isKeyboardAccessible(element: HTMLElement): boolean {
  const tabIndex = element.getAttribute('tabindex');
  const role = element.getAttribute('role');

  // Elements with tabindex >= 0 are keyboard accessible
  if (tabIndex && parseInt(tabIndex) >= 0) return true;

  // Interactive elements are keyboard accessible by default
  const interactiveRoles = [
    'button', 'link', 'menuitem', 'tab', 'option', 'checkbox', 'radio',
    'textbox', 'combobox', 'listbox', 'slider', 'spinbutton',
  ];

  return interactiveRoles.includes(role || '');
}

/**
 * Get accessibility issues for an element
 */
export function getAccessibilityIssues(element: HTMLElement): string[] {
  const issues: string[] = [];

  if (!hasProperAriaAttributes(element)) {
    issues.push('Missing proper ARIA attributes');
  }

  if (!isKeyboardAccessible(element)) {
    issues.push('Not keyboard accessible');
  }

  const contrast = getContrastRatio(
    getComputedStyle(element).color,
    getComputedStyle(element).backgroundColor
  );

  if (contrast < 4.5) {
    issues.push('Insufficient color contrast');
  }

  return issues;
}
