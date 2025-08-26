/**
 * Functions for processing and filtering Nominatim API responses
 * Pure functions that transform raw API data into application-friendly formats
 */

import type { Feature, Polygon, MultiPolygon } from 'geojson';
import type { 
  NominatimResponse, 
  NominatimSearchResult, 
  ProcessedPlace, 
  PlaceSearchResult 
} from './types';

/**
 * Check if a Nominatim result is a relevant place for our application
 */
export function isRelevantPlace(result: NominatimSearchResult): boolean {
  const props = result.properties || {};
  
  // Accept if it has polygon geometry and is a relevant place type
  const hasRelevantClass = 
    props.class === 'boundary' || 
    props.class === 'place' ||
    props.class === undefined; // Accept undefined class if type is relevant
  
  const hasRelevantType = 
    props.type === 'administrative' ||
    props.type === 'city' ||
    props.type === 'town' ||
    props.type === 'village' ||
    props.type === 'municipality' ||
    props.type === 'state' ||
    props.type === 'country';
  
  const hasPolygonGeometry = 
    result.geometry?.type === 'Polygon' || 
    result.geometry?.type === 'MultiPolygon';
  
  return hasRelevantClass && hasRelevantType && hasPolygonGeometry;
}

/**
 * Extract and process place names from Nominatim result
 */
export function processPlaceNames(result: NominatimSearchResult): {
  localName: string;
  englishName: string;
  displayName: string;
  rawDisplayName: string;
} {
  const props = result.properties || {};
  
  // Extract names from various sources
  const nameDetails = (result as unknown as Record<string, unknown>)['nameDetails'] || 
                     props.namedetails as Record<string, string> | undefined;
  
  const localName = (props.name as string) || '';
  const englishName = (nameDetails as Record<string, string>)?.['name:en'] || '';
  const rawDisplayName = (props.display_name as string) || '';
  
  // Create best display name - prefer local name, show English in parentheses if different
  let displayName = localName || englishName || rawDisplayName;
  if (localName && englishName && localName !== englishName && !rawDisplayName.includes(englishName)) {
    displayName = `${localName} (${englishName})`;
  }
  
  return {
    localName,
    englishName,
    displayName,
    rawDisplayName
  };
}

/**
 * Convert Nominatim result to ProcessedPlace
 */
export function processPlace(result: NominatimSearchResult): ProcessedPlace {
  const { localName, englishName, displayName, rawDisplayName } = processPlaceNames(result);
  const props = result.properties || {};
  
  // Generate OSM ID for boundary lookup
  let osmId: string | undefined;
  if (props.osm_type && props.osm_id) {
    const prefix = props.osm_type === 'relation' ? 'R' : props.osm_type === 'way' ? 'W' : 'N';
    osmId = `${prefix}${props.osm_id}`;
  }
  
  return {
    feature: result,
    displayName,
    localName,
    englishName,
    rawDisplayName,
    osmId,
    hasPolygon: result.geometry?.type === 'Polygon' || result.geometry?.type === 'MultiPolygon'
  };
}

/**
 * Filter and process Nominatim search results
 */
export function processSearchResults(response: NominatimResponse): ProcessedPlace[] {
  const relevantResults = (response.features || []).filter(isRelevantPlace);
  
  // Process each result and deduplicate by display name
  const processed: ProcessedPlace[] = [];
  const seen = new Set<string>();
  
  for (const result of relevantResults) {
    const place = processPlace(result);
    
    if (!seen.has(place.displayName)) {
      seen.add(place.displayName);
      processed.push(place);
    }
  }
  
  return processed;
}

/**
 * Convert ProcessedPlace back to GeoJSON Feature for map rendering
 */
export function toGeoJsonFeature(place: ProcessedPlace): Feature<Polygon | MultiPolygon> {
  const feature = place.feature;
  
  // Ensure the properties include our processed names
  const enhancedProperties = {
    ...feature.properties,
    name: place.displayName,
    originalName: place.localName,
    englishName: place.englishName,
  };
  
  return {
    type: 'Feature',
    geometry: feature.geometry as Polygon | MultiPolygon,
    properties: enhancedProperties
  };
}

/**
 * Filter results to only include those with polygon geometry (for simple filtering)
 */
export function filterPolygonResults(response: NominatimResponse): NominatimSearchResult[] {
  return (response.features || []).filter(
    (result): result is NominatimSearchResult => 
      result.geometry?.type === 'Polygon' || result.geometry?.type === 'MultiPolygon'
  );
}

/**
 * Create a comprehensive search result object
 */
export function createPlaceSearchResult(
  response: NominatimResponse,
  places: ProcessedPlace[] = [],
  errors: string[] = [],
  usedFallback = false
): PlaceSearchResult {
  return {
    places,
    rawResponse: response,
    errors,
    usedFallback
  };
}
