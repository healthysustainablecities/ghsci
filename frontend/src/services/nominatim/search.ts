/**
 * High-level place search functions with fallback strategies
 * Combines API calls and processing for complete search workflows
 */

import type { PlaceSearchOptions, PlaceSearchResult, ProcessedPlace } from './types';
import { searchPlaces, lookupBoundaries, searchCityAlternative, formatOsmId } from './api';
import { 
  processSearchResults, 
  filterPolygonResults, 
  processPlace, 
  createPlaceSearchResult 
} from './processing';

/**
 * Default search options
 */
const DEFAULT_SEARCH_OPTIONS: Partial<PlaceSearchOptions> = {
  limit: 15,
  includePolygon: true,
  includeAddressDetails: true,
  includeExtraTags: true,
  includeNameDetails: true,
  acceptLanguage: 'en,it,es,fr,de',
  userAgent: 'ghsci-frontend/1.0'
};

/**
 * Comprehensive place search with multiple fallback strategies
 */
export async function searchPlacesWithFallback(
  query: string,
  options: Partial<PlaceSearchOptions> = {}
): Promise<PlaceSearchResult> {
  const searchOptions: PlaceSearchOptions = {
    ...DEFAULT_SEARCH_OPTIONS,
    ...options,
    query
  };
  
  const errors: string[] = [];
  let usedFallback = false;
  
  try {
    // Primary search: full search with polygon requirement
    const primaryResponse = await searchPlaces(searchOptions);
    const primaryPlaces = processSearchResults(primaryResponse);
    
    if (primaryPlaces.length > 0) {
      return createPlaceSearchResult(primaryResponse, primaryPlaces, errors, usedFallback);
    }
    
    // Fallback 1: If no polygon results, try to fetch boundary for first result
    if (primaryResponse.features && primaryResponse.features.length > 0) {
      usedFallback = true;
      const firstResult = primaryResponse.features[0];
      const props = firstResult.properties;
      
      if (props?.osm_type && props?.osm_id) {
        try {
          const osmId = formatOsmId(props.osm_type, props.osm_id);
          const boundaryResponse = await lookupBoundaries([osmId], {
            includeNameDetails: searchOptions.includeNameDetails,
            acceptLanguage: searchOptions.acceptLanguage,
            userAgent: searchOptions.userAgent
          });
          
          const boundaryPlaces: ProcessedPlace[] = [];
          const boundaryResults = filterPolygonResults(boundaryResponse);
          
          for (const boundaryResult of boundaryResults) {
            // Merge properties from original result with boundary data
            const enhancedResult = {
              ...boundaryResult,
              properties: { ...props, ...boundaryResult.properties }
            };
            
            boundaryPlaces.push(processPlace(enhancedResult));
          }
          
          if (boundaryPlaces.length > 0) {
            return createPlaceSearchResult(boundaryResponse, boundaryPlaces, errors, usedFallback);
          }
        } catch (boundaryError) {
          errors.push(`Boundary lookup failed: ${boundaryError instanceof Error ? boundaryError.message : 'Unknown error'}`);
        }
      }
    }
    
    // Fallback 2: Alternative search with city-specific terms
    try {
      const altResponse = await searchCityAlternative(query, {
        limit: searchOptions.limit,
        userAgent: searchOptions.userAgent
      });
      
      const altResults = filterPolygonResults(altResponse);
      const altPlaces: ProcessedPlace[] = [];
      const seen = new Set<string>();
      
      for (const result of altResults) {
        const place = processPlace(result);
        if (!seen.has(place.displayName)) {
          seen.add(place.displayName);
          altPlaces.push(place);
        }
      }
      
      if (altPlaces.length > 0) {
        return createPlaceSearchResult(altResponse, altPlaces, errors, true);
      }
    } catch (altError) {
      errors.push(`Alternative search failed: ${altError instanceof Error ? altError.message : 'Unknown error'}`);
    }
    
    // No results found after all attempts
    return createPlaceSearchResult(primaryResponse, [], errors, usedFallback);
    
  } catch (primaryError) {
    errors.push(`Primary search failed: ${primaryError instanceof Error ? primaryError.message : 'Unknown error'}`);
    
    // Return empty result with error
    return createPlaceSearchResult(
      { type: 'FeatureCollection', licence: '', features: [] },
      [],
      errors,
      usedFallback
    );
  }
}

/**
 * Simple place search without fallbacks (for when you know what you're looking for)
 */
export async function searchPlacesSimple(
  query: string,
  options: Partial<PlaceSearchOptions> = {}
): Promise<PlaceSearchResult> {
  const searchOptions: PlaceSearchOptions = {
    ...DEFAULT_SEARCH_OPTIONS,
    ...options,
    query
  };
  
  try {
    const response = await searchPlaces(searchOptions);
    const places = processSearchResults(response);
    
    return createPlaceSearchResult(response, places, [], false);
  } catch (error) {
    const errorMessage = error instanceof Error ? error.message : 'Unknown error';
    return createPlaceSearchResult(
      { type: 'FeatureCollection', licence: '', features: [] },
      [],
      [errorMessage],
      false
    );
  }
}

/**
 * Search for a specific place and return the best match
 */
export async function findBestPlace(
  query: string,
  options: Partial<PlaceSearchOptions> = {}
): Promise<ProcessedPlace | null> {
  const result = await searchPlacesWithFallback(query, options);
  
  // Return the first (highest importance) result
  return result.places.length > 0 ? result.places[0] : null;
}
