/**
 * Accessibility Hook
 *
 * React hook for managing accessibility features including
 * keyboard navigation, focus management, and ARIA attributes.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import {
    announceToScreenReader,
    createKeyboardHandler,
    FocusManager,
    type AriaProps,
    type KeyboardHandler,
} from '../utils/accessibility';

// ============================================================================
// Focus Management Hook
// ============================================================================

export function useFocusManagement() {
  const containerRef = useRef<HTMLElement>(null);
  const [focusedIndex, setFocusedIndex] = useState(-1);

  const focusFirst = useCallback(() => {
    if (containerRef.current) {
      FocusManager.focusFirst(containerRef.current);
    }
  }, []);

  const focusLast = useCallback(() => {
    if (containerRef.current) {
      FocusManager.focusLast(containerRef.current);
    }
  }, []);

  const focusNext = useCallback(() => {
    if (containerRef.current) {
      const focusable = containerRef.current.querySelectorAll('[tabindex]:not([tabindex="-1"]), button, a, input, select, textarea');
      const current = document.activeElement as HTMLElement;
      const currentIndex = Array.from(focusable).indexOf(current);

      if (currentIndex !== -1 && currentIndex < focusable.length - 1) {
        const next = focusable[currentIndex + 1] as HTMLElement;
        FocusManager.focus(next);
        setFocusedIndex(currentIndex + 1);
      }
    }
  }, []);

  const focusPrevious = useCallback(() => {
    if (containerRef.current) {
      const focusable = containerRef.current.querySelectorAll('[tabindex]:not([tabindex="-1"]), button, a, input, select, textarea');
      const current = document.activeElement as HTMLElement;
      const currentIndex = Array.from(focusable).indexOf(current);

      if (currentIndex > 0) {
        const previous = focusable[currentIndex - 1] as HTMLElement;
        FocusManager.focus(previous);
        setFocusedIndex(currentIndex - 1);
      }
    }
  }, []);

  const trapFocus = useCallback(() => {
    if (containerRef.current) {
      return FocusManager.trapFocus(containerRef.current);
    }
    return () => {};
  }, []);

  return {
    containerRef,
    focusedIndex,
    focusFirst,
    focusLast,
    focusNext,
    focusPrevious,
    trapFocus,
  };
}

// ============================================================================
// Keyboard Navigation Hook
// ============================================================================

export function useKeyboardNavigation(handlers: KeyboardHandler[]) {
  const handleKeyDown = useCallback(createKeyboardHandler(handlers), [handlers]);

  useEffect(() => {
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [handleKeyDown]);
}

// ============================================================================
// ARIA Hook
// ============================================================================

export function useAriaProps(options: {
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
  return {
    'aria-label': options.label,
    'aria-describedby': options.description,
    'aria-expanded': options.expanded,
    'aria-selected': options.selected,
    'aria-checked': options.checked,
    'aria-disabled': options.disabled,
    'aria-hidden': options.hidden,
    'aria-live': options.live,
    'aria-controls': options.controls,
    'aria-current': options.current,
    'aria-haspopup': options.haspopup,
    'aria-level': options.level,
    'aria-orientation': options.orientation,
    'aria-posinset': options.posinset,
    'aria-setsize': options.setsize,
    'aria-sort': options.sort,
    'aria-valuemin': options.valuemin,
    'aria-valuemax': options.valuemax,
    'aria-valuenow': options.valuenow,
    'aria-valuetext': options.valuetext,
    role: options.role,
  };
}

// ============================================================================
// Screen Reader Hook
// ============================================================================

export function useScreenReader() {
  const announce = useCallback((message: string, priority: 'polite' | 'assertive' = 'polite') => {
    announceToScreenReader(message, priority);
  }, []);

  const createScreenReaderText = useCallback((text: string) => {
    return createScreenReaderText(text);
  }, []);

  return {
    announce,
    createScreenReaderText,
  };
}

// ============================================================================
// Skip Link Hook
// ============================================================================

export function useSkipLink(targetId: string, label = 'Skip to main content') {
  const [isVisible, setIsVisible] = useState(false);

  const handleSkip = useCallback(() => {
    const target = document.getElementById(targetId);
    if (target) {
      FocusManager.focus(target);
      setIsVisible(false);
    }
  }, [targetId]);

  const handleKeyDown = useCallback((event: React.KeyboardEvent) => {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      handleSkip();
    }
  }, [handleSkip]);

  const showSkipLink = useCallback(() => {
    setIsVisible(true);
  }, []);

  const hideSkipLink = useCallback(() => {
    setIsVisible(false);
  }, []);

  // Show skip link when Tab is pressed
  useEffect(() => {
    const handleTabKey = (event: KeyboardEvent) => {
      if (event.key === 'Tab' && !event.shiftKey) {
        showSkipLink();
      }
    };

    document.addEventListener('keydown', handleTabKey);
    return () => document.removeEventListener('keydown', handleTabKey);
  }, [showSkipLink]);

  return {
    isVisible,
    handleSkip,
    handleKeyDown,
    showSkipLink,
    hideSkipLink,
    skipLinkProps: {
      onClick: handleSkip,
      onKeyDown: handleKeyDown,
      style: {
        position: 'absolute',
        top: '-40px',
        left: '6px',
        background: '#000',
        color: '#fff',
        padding: '8px',
        textDecoration: 'none',
        zIndex: 1000,
        ...(isVisible ? {} : { transform: 'translateY(-100%)' }),
        transition: 'transform 0.3s',
      },
    },
  };
}

// ============================================================================
// Live Region Hook
// ============================================================================

export function useLiveRegion() {
  const [messages, setMessages] = useState<string[]>([]);

  const announce = useCallback((message: string, priority: 'polite' | 'assertive' = 'polite') => {
    setMessages(prev => [...prev, message]);

    // Clear message after announcement
    setTimeout(() => {
      setMessages(prev => prev.filter(m => m !== message));
    }, 1000);
  }, []);

  const liveRegionProps = {
    'aria-live': 'polite' as const,
    'aria-atomic': true,
    className: 'sr-only',
  };

  return {
    announce,
    liveRegionProps,
    messages,
  };
}

// ============================================================================
// Focus Trap Hook
// ============================================================================

export function useFocusTrap(isActive = false) {
  const containerRef = useRef<HTMLElement>(null);
  const [isTrapped, setIsTrapped] = useState(false);

  useEffect(() => {
    if (isActive && containerRef.current) {
      const cleanup = FocusManager.trapFocus(containerRef.current);
      setIsTrapped(true);

      return () => {
        cleanup();
        setIsTrapped(false);
      };
    }
  }, [isActive]);

  return {
    containerRef,
    isTrapped,
  };
}

// ============================================================================
// Keyboard Shortcuts Hook
// ============================================================================

export function useKeyboardShortcuts(shortcuts: Record<string, () => void>) {
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      const key = event.key.toLowerCase();
      const modifiers = {
        ctrl: event.ctrlKey,
        alt: event.altKey,
        shift: event.shiftKey,
        meta: event.metaKey,
      };

      // Check for exact match
      const shortcutKey = Object.keys(shortcuts).find(s => {
        const [keyPart, ...modifierParts] = s.split('+');
        return keyPart === key &&
               modifierParts.every(mod => modifiers[mod as keyof typeof modifiers]);
      });

      if (shortcutKey) {
        event.preventDefault();
        shortcuts[shortcutKey]();
      }
    };

    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, [shortcuts]);
}

// ============================================================================
// Accessibility Testing Hook
// ============================================================================

export function useAccessibilityTesting() {
  const [issues, setIssues] = useState<string[]>([]);

  const testElement = useCallback((element: HTMLElement) => {
    const elementIssues: string[] = [];

    // Check ARIA attributes
    if (!element.getAttribute('aria-label') && !element.textContent?.trim()) {
      elementIssues.push('Missing accessible name');
    }

    // Check keyboard accessibility
    if (element.getAttribute('tabindex') === '-1' && !element.matches('button, a, input, select, textarea')) {
      elementIssues.push('Not keyboard accessible');
    }

    // Check color contrast (simplified)
    const style = getComputedStyle(element);
    const { color } = style;
    const { backgroundColor } = style;

    if (color === backgroundColor) {
      elementIssues.push('Text and background colors are the same');
    }

    setIssues(elementIssues);
    return elementIssues;
  }, []);

  const clearIssues = useCallback(() => {
    setIssues([]);
  }, []);

  return {
    issues,
    testElement,
    clearIssues,
  };
}
