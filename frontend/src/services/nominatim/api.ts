/**
 * Low-level Nominatim API client functions
 * Pure functions that handle HTTP requests to Nominatim endpoints
 */

import type { NominatimResponse, PlaceSearchOptions } from './types';

const DEFAULT_BASE_URL = 'https://nominatim.openstreetmap.org';
const DEFAULT_USER_AGENT = 'ghsci-frontend/1.0';
const DEFAULT_LIMIT = 15;

/**
 * Build search URL with parameters
 */
export function buildSearchUrl(options: PlaceSearchOptions, baseUrl = DEFAULT_BASE_URL): string {
  const url = new URL(`${baseUrl}/search`);
  
  url.searchParams.set('q', options.query);
  url.searchParams.set('format', 'geojson');
  url.searchParams.set('limit', String(options.limit ?? DEFAULT_LIMIT));
  
  if (options.includePolygon) {
    url.searchParams.set('polygon_geojson', '1');
  }
  
  if (options.includeAddressDetails) {
    url.searchParams.set('addressdetails', '1');
  }
  
  if (options.includeExtraTags) {
    url.searchParams.set('extratags', '1');
  }
  
  if (options.includeNameDetails) {
    url.searchParams.set('namedetails', '1');
  }
  
  if (options.acceptLanguage) {
    url.searchParams.set('accept-language', options.acceptLanguage);
  }
  
  return url.toString();
}

/**
 * Build lookup URL for OSM ID boundary fetching
 */
export function buildLookupUrl(
  osmIds: string[], 
  options: Partial<PlaceSearchOptions> = {},
  baseUrl = DEFAULT_BASE_URL
): string {
  const url = new URL(`${baseUrl}/lookup`);
  
  url.searchParams.set('osm_ids', osmIds.join(','));
  url.searchParams.set('format', 'geojson');
  url.searchParams.set('polygon_geojson', '1');
  
  if (options.includeNameDetails) {
    url.searchParams.set('namedetails', '1');
  }
  
  if (options.acceptLanguage) {
    url.searchParams.set('accept-language', options.acceptLanguage);
  }
  
  return url.toString();
}

/**
 * Format OSM ID for Nominatim lookup endpoint
 */
export function formatOsmId(osmType: string, osmId: number): string {
  const prefix = osmType === 'relation' ? 'R' : osmType === 'way' ? 'W' : 'N';
  return `${prefix}${osmId}`;
}

/**
 * Make HTTP request to Nominatim with proper headers
 */
export async function makeNominatimRequest(
  url: string, 
  userAgent = DEFAULT_USER_AGENT
): Promise<NominatimResponse> {
  const response = await fetch(url, {
    headers: {
      'Accept-Language': 'en',
      'User-Agent': userAgent,
    },
  });
  
  if (!response.ok) {
    throw new Error(`Nominatim request failed: ${response.status} ${response.statusText}`);
  }
  
  const data = await response.json() as NominatimResponse;
  return data;
}

/**
 * Search for places using Nominatim search endpoint
 */
export async function searchPlaces(options: PlaceSearchOptions): Promise<NominatimResponse> {
  const url = buildSearchUrl(options);
  return makeNominatimRequest(url, options.userAgent);
}

/**
 * Lookup place boundaries using Nominatim lookup endpoint
 */
export async function lookupBoundaries(
  osmIds: string[], 
  options: Partial<PlaceSearchOptions> = {}
): Promise<NominatimResponse> {
  const url = buildLookupUrl(osmIds, options);
  return makeNominatimRequest(url, options.userAgent);
}

/**
 * Alternative search with city-specific terms
 */
export async function searchCityAlternative(
  baseQuery: string,
  options: Partial<PlaceSearchOptions> = {}
): Promise<NominatimResponse> {
  const alternativeOptions: PlaceSearchOptions = {
    ...options,
    query: `${baseQuery} city OR ${baseQuery} comune OR ${baseQuery} municipality`,
    limit: options.limit ?? 10,
    includePolygon: true,
    includeNameDetails: true,
    acceptLanguage: 'local,en',
  };
  
  return searchPlaces(alternativeOptions);
}
