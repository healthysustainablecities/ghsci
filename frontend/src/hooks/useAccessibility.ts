/**
 * Accessibility Hooks
 * React hooks for enhanced accessibility features
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { accessibility } from '../utils/accessibility';

// Hook for focus management
export function useFocusTrap(isActive: boolean = true) {
  const containerRef = useRef<HTMLElement>(null);

  useEffect(() => {
    if (isActive && containerRef.current) {
      const cleanup = accessibility.trapFocus(containerRef.current);
      return cleanup;
    }
  }, [isActive]);

  return containerRef;
}

// Hook for announcing messages to screen readers
export function useScreenReaderAnnouncement() {
  const announce = useCallback(
    (message: string, priority: 'polite' | 'assertive' = 'polite') => {
      accessibility.announceToScreenReader(message, priority);
    },
    []
  );

  return announce;
}

// Hook for arrow key navigation
export function useArrowNavigation<T extends HTMLElement>(
  orientation: 'horizontal' | 'vertical' = 'vertical'
) {
  const [currentIndex, setCurrentIndex] = useState(0);
  const itemsRef = useRef<T[]>([]);

  const handleKeyDown = useCallback(
    (event: KeyboardEvent) => {
      const newIndex = accessibility.handleArrowNavigation(
        event,
        itemsRef.current,
        currentIndex,
        orientation
      );
      setCurrentIndex(newIndex);
    },
    [currentIndex, orientation]
  );

  const registerItem = useCallback((element: T | null, index: number) => {
    if (element) {
      itemsRef.current[index] = element;
    }
  }, []);

  return {
    currentIndex,
    setCurrentIndex,
    registerItem,
    handleKeyDown,
  };
}

// Hook for media query preferences
export function useAccessibilityPreferences() {
  const [preferences, setPreferences] = useState({
    reducedMotion: accessibility.prefersReducedMotion(),
    highContrast: accessibility.prefersHighContrast(),
    colorScheme: accessibility.getPreferredColorScheme(),
  });

  useEffect(() => {
    const reducedMotionQuery = window.matchMedia(
      '(prefers-reduced-motion: reduce)'
    );
    const highContrastQuery = window.matchMedia('(prefers-contrast: high)');
    const colorSchemeQuery = window.matchMedia('(prefers-color-scheme: dark)');

    const updatePreferences = () => {
      setPreferences({
        reducedMotion: reducedMotionQuery.matches,
        highContrast: highContrastQuery.matches,
        colorScheme: colorSchemeQuery.matches ? 'dark' : 'light',
      });
    };

    reducedMotionQuery.addEventListener('change', updatePreferences);
    highContrastQuery.addEventListener('change', updatePreferences);
    colorSchemeQuery.addEventListener('change', updatePreferences);

    return () => {
      reducedMotionQuery.removeEventListener('change', updatePreferences);
      highContrastQuery.removeEventListener('change', updatePreferences);
      colorSchemeQuery.removeEventListener('change', updatePreferences);
    };
  }, []);

  return preferences;
}

// Hook for generating stable IDs
export function useId(prefix: string = 'id'): string {
  const [id] = useState(() => accessibility.generateId(prefix));
  return id;
}

// Hook for managing ARIA states
export function useAriaState(initialExpanded: boolean = false) {
  const [expanded, setExpanded] = useState(initialExpanded);
  const [selected, setSelected] = useState(false);

  const toggleExpanded = useCallback(() => {
    setExpanded(prev => !prev);
  }, []);

  const toggleSelected = useCallback(() => {
    setSelected(prev => !prev);
  }, []);

  return {
    expanded,
    selected,
    setExpanded,
    setSelected,
    toggleExpanded,
    toggleSelected,
    ariaProps: {
      'aria-expanded': expanded,
      'aria-selected': selected,
    },
  };
}

// Hook for skip links
export function useSkipLink(targetId: string, label?: string) {
  useEffect(() => {
    const skipLink = accessibility.createSkipLink(targetId, label);
    document.body.prepend(skipLink);

    return () => {
      if (document.body.contains(skipLink)) {
        document.body.removeChild(skipLink);
      }
    };
  }, [targetId, label]);
}

// Hook for accessibility validation (development only)
export function useAccessibilityValidation(
  enabled: boolean = process.env.NODE_ENV === 'development'
) {
  const containerRef = useRef<HTMLElement>(null);
  const [issues, setIssues] = useState<string[]>([]);

  useEffect(() => {
    if (enabled && containerRef.current) {
      const foundIssues = accessibility.validateAccessibility(
        containerRef.current
      );
      setIssues(foundIssues);

      if (foundIssues.length > 0) {
        console.warn('Accessibility issues found:', foundIssues);
      }
    }
  }, [enabled]);

  return { containerRef, issues };
}

// Export all hooks
export const accessibilityHooks = {
  useFocusTrap,
  useScreenReaderAnnouncement,
  useArrowNavigation,
  useAccessibilityPreferences,
  useId,
  useAriaState,
  useSkipLink,
  useAccessibilityValidation,
};

export default accessibilityHooks;
