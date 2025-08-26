/**
 * Nominatim Service - Reusable place search functionality
 * 
 * This module provides a clean, framework-agnostic interface for searching places
 * using the Nominatim API. It can be used in React components, Node.js scripts,
 * or any other JavaScript environment.
 * 
 * Features:
 * - Multiple fallback search strategies
 * - Multilingual name support
 * - TypeScript interfaces for all responses
 * - Pure functions with no side effects
 * - Comprehensive error handling
 * 
 * @example
 * ```typescript
 * import { searchPlacesWithFallback, findBestPlace } from '@/services/nominatim';
 * 
 * // Search with all fallback strategies
 * const result = await searchPlacesWithFallback('Firenze');
 * console.log(result.places); // Array of ProcessedPlace objects
 * 
 * // Find the best single match
 * const place = await findBestPlace('Turin, Italy');
 * if (place) {
 *   console.log(place.displayName); // "Torino (Turin)"
 *   console.log(place.feature.geometry); // GeoJSON geometry
 * }
 * ```
 */

// Main search functions
export { 
  searchPlacesWithFallback, 
  searchPlacesSimple, 
  findBestPlace 
} from './search';

// Low-level API functions
export { 
  searchPlaces, 
  lookupBoundaries, 
  searchCityAlternative,
  buildSearchUrl,
  buildLookupUrl,
  formatOsmId,
  makeNominatimRequest
} from './api';

// Processing utilities
export { 
  processSearchResults,
  processPlace,
  processPlaceNames,
  isRelevantPlace,
  toGeoJsonFeature,
  filterPolygonResults,
  createPlaceSearchResult
} from './processing';

// TypeScript interfaces
export type {
  PlaceSearchOptions,
  PlaceSearchResult,
  ProcessedPlace,
  NominatimResponse,
  NominatimSearchResult,
  NominatimFeatureProperties
} from './types';
