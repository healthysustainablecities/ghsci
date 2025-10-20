/**
 * Query Key Factory
 *
 * Centralized query key management for React Query
 * to ensure consistent and type-safe query keys across the application.
 */

import { QUERY_KEYS } from '../constants/app';

/**
 * Base query keys
 */
export const queryKeys = {
  // Projects
  projects: {
    all: [QUERY_KEYS.PROJECTS] as const,
    lists: () => [...queryKeys.projects.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.projects.lists(), { filters }] as const,
    details: () => [...queryKeys.projects.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.projects.details(), id] as const,
  },

  // Indicators
  indicators: {
    all: [QUERY_KEYS.INDICATORS] as const,
    lists: () => [...queryKeys.indicators.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.indicators.lists(), { filters }] as const,
    details: () => [...queryKeys.indicators.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.indicators.details(), id] as const,
  },

  // Tasks/Jobs
  tasks: {
    all: [QUERY_KEYS.TASKS] as const,
    lists: () => [...queryKeys.tasks.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.tasks.lists(), { filters }] as const,
    details: () => [...queryKeys.tasks.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.tasks.details(), id] as const,
    status: (id: string) => [...queryKeys.tasks.detail(id), 'status'] as const,
    logs: (id: string) => [...queryKeys.tasks.detail(id), 'logs'] as const,
  },

  // Results
  results: {
    all: [QUERY_KEYS.RESULTS] as const,
    lists: () => [...queryKeys.results.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.results.lists(), { filters }] as const,
    details: () => [...queryKeys.results.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.results.details(), id] as const,
    byTask: (taskId: string) => [...queryKeys.results.list({ taskId })] as const,
  },

  // Tiles
  tiles: {
    all: ['tiles'] as const,
    metadata: (url: string) => [...queryKeys.tiles.all, 'metadata', url] as const,
    bounds: (url: string) => [...queryKeys.tiles.all, 'bounds', url] as const,
    info: (url: string) => [...queryKeys.tiles.all, 'info', url] as const,
  },

  // Vectors
  vectors: {
    all: ['vectors'] as const,
    metadata: (path: string) => ['vectors', 'metadata', path] as const,
    stats: (path: string, attribute: string) => ['vectors', 'stats', path, attribute] as const,
  },

  // Settings
  settings: {
    all: [QUERY_KEYS.SETTINGS] as const,
    project: (projectId: string) => [...queryKeys.settings.all, 'project', projectId] as const,
    global: () => [...queryKeys.settings.all, 'global'] as const,
  },

  // Regions
  regions: {
    all: [QUERY_KEYS.REGIONS] as const,
    lists: () => [...queryKeys.regions.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.regions.lists(), { filters }] as const,
    details: () => [...queryKeys.regions.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.regions.details(), id] as const,
  },

  // POIs
  pois: {
    all: [QUERY_KEYS.POIS] as const,
    lists: () => [...queryKeys.pois.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.pois.lists(), { filters }] as const,
    details: () => [...queryKeys.pois.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.pois.details(), id] as const,
  },

  // Population
  population: {
    all: [QUERY_KEYS.POPULATION] as const,
    lists: () => [...queryKeys.population.all, 'list'] as const,
    list: (filters: Record<string, unknown>) => [...queryKeys.population.lists(), { filters }] as const,
    details: () => [...queryKeys.population.all, 'detail'] as const,
    detail: (id: string) => [...queryKeys.population.details(), id] as const,
  },
} as const;

/**
 * Helper function to create query keys with type safety
 */
export function createQueryKey<T extends readonly unknown[]>(key: T): T {
  return key;
}

/**
 * Helper function to invalidate related queries
 */
export function getRelatedQueryKeys(key: readonly unknown[]) {
  const [root] = key;

  switch (root) {
    case QUERY_KEYS.PROJECTS:
      return [queryKeys.projects.all];
    case QUERY_KEYS.INDICATORS:
      return [queryKeys.indicators.all];
    case QUERY_KEYS.TASKS:
      return [queryKeys.tasks.all];
    case QUERY_KEYS.RESULTS:
      return [queryKeys.results.all];
    case QUERY_KEYS.SETTINGS:
      return [queryKeys.settings.all];
    case QUERY_KEYS.REGIONS:
      return [queryKeys.regions.all];
    case QUERY_KEYS.POIS:
      return [queryKeys.pois.all];
    case QUERY_KEYS.POPULATION:
      return [queryKeys.population.all];
    default:
      return [];
  }
}

/**
 * Type-safe query key extractor
 */
export type QueryKey = typeof queryKeys[keyof typeof queryKeys][keyof typeof queryKeys[keyof typeof queryKeys]];
