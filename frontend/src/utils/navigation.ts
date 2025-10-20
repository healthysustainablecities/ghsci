/**
 * Navigation Utilities
 *
 * Centralized navigation helpers to replace direct DOM manipulation
 * and provide consistent navigation patterns across the application.
 */

import { ROUTES } from '../constants/app';
import { Logger } from './logger';

// ============================================================================
// Types
// ============================================================================

export interface NavigationOptions {
  replace?: boolean;
  state?: Record<string, unknown>;
  scroll?: boolean;
}

export interface NavigationResult {
  success: boolean;
  error?: Error;
}

// ============================================================================
// Navigation Helper Class
// ============================================================================

export class NavigationHelper {
  private static instance: NavigationHelper;
  private router: any = null; // Will be set by the router instance

  private constructor() {}

  static getInstance(): NavigationHelper {
    if (!NavigationHelper.instance) {
      NavigationHelper.instance = new NavigationHelper();
    }
    return NavigationHelper.instance;
  }

  /**
   * Set the router instance (should be called during app initialization)
   */
  setRouter(router: any): void {
    this.router = router;
  }

  /**
   * Navigate to a route
   */
  async navigateTo(
    path: string,
    options: NavigationOptions = {}
  ): Promise<NavigationResult> {
    try {
      if (!this.router) {
        throw new Error('Router not initialized');
      }

      const { replace = false, state, scroll = true } = options;

      if (replace) {
        this.router.replace(path, { state });
      } else {
        this.router.push(path, { state });
      }

      // Scroll to top if requested
      if (scroll) {
        window.scrollTo(0, 0);
      }

      Logger.info('Navigation successful', 'NavigationHelper.navigateTo', {
        path,
        options,
      });

      return { success: true };
    } catch (error) {
      Logger.error('Navigation failed', 'NavigationHelper.navigateTo', {
        error,
        path,
        options,
      });

      return { success: false, error: error as Error };
    }
  }

  /**
   * Navigate back
   */
  async goBack(): Promise<NavigationResult> {
    try {
      if (!this.router) {
        throw new Error('Router not initialized');
      }

      this.router.back();

      Logger.info('Navigation back successful', 'NavigationHelper.goBack');

      return { success: true };
    } catch (error) {
      Logger.error('Navigation back failed', 'NavigationHelper.goBack', {
        error,
      });

      return { success: false, error: error as Error };
    }
  }

  /**
   * Navigate to home page
   */
  async goHome(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.HOME, options);
  }

  /**
   * Navigate to indicators page
   */
  async goToIndicators(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.INDICATORS, options);
  }

  /**
   * Navigate to results page
   */
  async goToResults(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.RESULTS, options);
  }

  /**
   * Navigate to settings page
   */
  async goToSettings(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.SETTINGS, options);
  }

  /**
   * Navigate to projects page
   */
  async goToProjects(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.PROJECTS, options);
  }

  /**
   * Navigate to tasks page
   */
  async goToTasks(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.TASKS, options);
  }

  /**
   * Navigate to debug page
   */
  async goToDebug(options: NavigationOptions = {}): Promise<NavigationResult> {
    return this.navigateTo(ROUTES.DEBUG, options);
  }

  /**
   * Get current path
   */
  getCurrentPath(): string {
    if (typeof window === 'undefined') return '';
    return window.location.pathname;
  }

  /**
   * Check if current path matches a route
   */
  isCurrentRoute(route: string): boolean {
    return this.getCurrentPath() === route;
  }

  /**
   * Check if current path starts with a route
   */
  isCurrentRoutePrefix(prefix: string): boolean {
    return this.getCurrentPath().startsWith(prefix);
  }

  /**
   * Get route parameters
   */
  getRouteParams(): Record<string, string> {
    if (typeof window === 'undefined') return {};

    const params = new URLSearchParams(window.location.search);
    const result: Record<string, string> = {};

    for (const [key, value] of params.entries()) {
      result[key] = value;
    }

    return result;
  }

  /**
   * Get route state
   */
  getRouteState(): Record<string, unknown> | null {
    if (typeof window === 'undefined') return null;

    try {
      return (window.history.state as Record<string, unknown>) || null;
    } catch {
      return null;
    }
  }

  /**
   * Update URL without navigation
   */
  updateURL(
    path: string,
    options: { replace?: boolean; state?: Record<string, unknown> } = {}
  ): void {
    if (typeof window === 'undefined') return;

    const { replace = false, state } = options;

    try {
      if (replace) {
        window.history.replaceState(state, '', path);
      } else {
        window.history.pushState(state, '', path);
      }

      // Dispatch popstate event to notify listeners
      window.dispatchEvent(new PopStateEvent('popstate', { state }));

      Logger.info('URL updated', 'NavigationHelper.updateURL', { path, options });
    } catch (error) {
      Logger.error('Failed to update URL', 'NavigationHelper.updateURL', {
        error,
        path,
        options,
      });
    }
  }

  /**
   * Reload current page
   */
  reload(): void {
    if (typeof window === 'undefined') return;
    window.location.reload();
  }

  /**
   * Navigate to external URL
   */
  navigateToExternal(url: string, options: { target?: string } = {}): void {
    if (typeof window === 'undefined') return;

    const { target = '_blank' } = options;

    try {
      window.open(url, target);
      Logger.info('External navigation', 'NavigationHelper.navigateToExternal', {
        url,
        target,
      });
    } catch (error) {
      Logger.error('External navigation failed', 'NavigationHelper.navigateToExternal', {
        error,
        url,
        target,
      });
    }
  }
}

// ============================================================================
// Global Navigation Instance
// ============================================================================

export const navigation = NavigationHelper.getInstance();

// ============================================================================
// React Hook for Navigation
// ============================================================================

export function useNavigation() {
  return {
    navigateTo: navigation.navigateTo.bind(navigation),
    goBack: navigation.goBack.bind(navigation),
    goHome: navigation.goHome.bind(navigation),
    goToIndicators: navigation.goToIndicators.bind(navigation),
    goToResults: navigation.goToResults.bind(navigation),
    goToSettings: navigation.goToSettings.bind(navigation),
    goToProjects: navigation.goToProjects.bind(navigation),
    goToTasks: navigation.goToTasks.bind(navigation),
    goToDebug: navigation.goToDebug.bind(navigation),
    getCurrentPath: navigation.getCurrentPath.bind(navigation),
    isCurrentRoute: navigation.isCurrentRoute.bind(navigation),
    isCurrentRoutePrefix: navigation.isCurrentRoutePrefix.bind(navigation),
    getRouteParams: navigation.getRouteParams.bind(navigation),
    getRouteState: navigation.getRouteState.bind(navigation),
    updateURL: navigation.updateURL.bind(navigation),
    reload: navigation.reload.bind(navigation),
    navigateToExternal: navigation.navigateToExternal.bind(navigation),
  };
}

// ============================================================================
// Utility Functions
// ============================================================================

/**
 * Build URL with query parameters
 */
export function buildURL(
  path: string,
  params: Record<string, string | number | boolean> = {}
): string {
  const url = new URL(path, window.location.origin);

  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null) {
      url.searchParams.set(key, String(value));
    }
  });

  return url.pathname + url.search;
}

/**
 * Parse query parameters from URL
 */
export function parseQueryParams(search: string = window.location.search): Record<string, string> {
  const params = new URLSearchParams(search);
  const result: Record<string, string> = {};

  for (const [key, value] of params.entries()) {
    result[key] = value;
  }

  return result;
}

/**
 * Check if a route is active
 */
export function isRouteActive(route: string, currentPath?: string): boolean {
  const path = currentPath || (typeof window !== 'undefined' ? window.location.pathname : '');
  return path === route;
}

/**
 * Check if a route prefix is active
 */
export function isRoutePrefixActive(prefix: string, currentPath?: string): boolean {
  const path = currentPath || (typeof window !== 'undefined' ? window.location.pathname : '');
  return path.startsWith(prefix);
}

/**
 * Get breadcrumb data for current route
 */
export function getBreadcrumbs(): Array<{ label: string; path: string; active: boolean }> {
  const path = typeof window !== 'undefined' ? window.location.pathname : '';

  const breadcrumbs: Array<{ label: string; path: string; active: boolean }> = [
    { label: 'Home', path: ROUTES.HOME, active: isRouteActive(ROUTES.HOME, path) },
  ];

  if (path.startsWith(ROUTES.INDICATORS)) {
    breadcrumbs.push({ label: 'Indicators', path: ROUTES.INDICATORS, active: isRouteActive(ROUTES.INDICATORS, path) });
  }

  if (path.startsWith(ROUTES.RESULTS)) {
    breadcrumbs.push({ label: 'Results', path: ROUTES.RESULTS, active: isRouteActive(ROUTES.RESULTS, path) });
  }

  if (path.startsWith(ROUTES.SETTINGS)) {
    breadcrumbs.push({ label: 'Settings', path: ROUTES.SETTINGS, active: isRouteActive(ROUTES.SETTINGS, path) });
  }

  if (path.startsWith(ROUTES.PROJECTS)) {
    breadcrumbs.push({ label: 'Projects', path: ROUTES.PROJECTS, active: isRouteActive(ROUTES.PROJECTS, path) });
  }

  if (path.startsWith(ROUTES.TASKS)) {
    breadcrumbs.push({ label: 'Tasks', path: ROUTES.TASKS, active: isRouteActive(ROUTES.TASKS, path) });
  }

  if (path.startsWith(ROUTES.DEBUG)) {
    breadcrumbs.push({ label: 'Debug', path: ROUTES.DEBUG, active: isRouteActive(ROUTES.DEBUG, path) });
  }

  return breadcrumbs;
}
