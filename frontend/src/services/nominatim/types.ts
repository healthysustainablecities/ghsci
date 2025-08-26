/**
 * TypeScript interfaces for Nominatim API responses
 * Based on: https://nominatim.org/release-docs/develop/api/Output/
 */

export interface NominatimFeatureProperties {
  place_id?: number;
  licence?: string;
  osm_type?: 'node' | 'way' | 'relation';
  osm_id?: number;
  lat?: string;
  lon?: string;
  class?: string;
  type?: string;
  place_rank?: number;
  importance?: number;
  addresstype?: string;
  name?: string;
  display_name?: string;
  namedetails?: Record<string, string>;
  boundingbox?: [string, string, string, string]; // [min_lat, max_lat, min_lon, max_lon]
  
  // Additional properties that might be present
  [key: string]: unknown;
}

export interface NominatimSearchResult {
  type: 'Feature';
  geometry: {
    type: 'Point' | 'Polygon' | 'MultiPolygon' | 'LineString' | 'MultiLineString';
    coordinates: unknown; // Varies by geometry type
  };
  properties: NominatimFeatureProperties;
}

export interface NominatimResponse {
  type: 'FeatureCollection';
  licence: string;
  features: NominatimSearchResult[];
  
  // Additional top-level properties from Nominatim
  nameDetails?: Record<string, string>;
  [key: string]: unknown;
}

export interface PlaceSearchOptions {
  /** Search query string */
  query: string;
  
  /** Maximum number of results to return */
  limit?: number;
  
  /** Include polygon geometry in response */
  includePolygon?: boolean;
  
  /** Include address details */
  includeAddressDetails?: boolean;
  
  /** Include extra tags */
  includeExtraTags?: boolean;
  
  /** Include name details for multilingual support */
  includeNameDetails?: boolean;
  
  /** Preferred languages for response (e.g., 'en,it,es,fr,de') */
  acceptLanguage?: string;
  
  /** Custom User-Agent string */
  userAgent?: string;
}

export interface ProcessedPlace {
  /** Original Nominatim feature */
  feature: NominatimSearchResult;
  
  /** Best display name (local name with English in parentheses if different) */
  displayName: string;
  
  /** Original local name */
  localName: string;
  
  /** English name if available */
  englishName: string;
  
  /** Raw display name from Nominatim */
  rawDisplayName: string;
  
  /** OSM identifier for boundary lookup */
  osmId?: string;
  
  /** Whether this place has polygon geometry */
  hasPolygon: boolean;
}

export interface PlaceSearchResult {
  /** Successfully processed places */
  places: ProcessedPlace[];
  
  /** Original Nominatim response */
  rawResponse: NominatimResponse;
  
  /** Any errors encountered during processing */
  errors: string[];
  
  /** Whether fallback searches were attempted */
  usedFallback: boolean;
}
