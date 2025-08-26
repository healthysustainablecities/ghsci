import type { Feature, Polygon, MultiPolygon } from 'geojson';

/**
 * Geographic extent information that can be used to pre-fill indicator parameters
 */
export interface GeographicExtent {
  /** Place name (e.g., "Turin, Italy") */
  place?: string;
  
  /** Bounding box coordinates [west, south, east, north] */
  bounds?: [number, number, number, number];
  
  /** GeoJSON geometry feature */
  geometry?: Feature<Polygon | MultiPolygon>;
  
  /** Coordinate Reference System (e.g., "EPSG:4326") */
  crs?: string;
  
  /** Human-readable description of the extent */
  description?: string;
}

/**
 * Geographic extent with additional metadata
 */
export interface GeographicExtentWithMetadata extends GeographicExtent {
  /** When the extent was last updated */
  lastUpdated: Date;
  
  /** Source of the extent (user input, place search, etc.) */
  source: 'place' | 'bounds' | 'polygon' | 'manual';
  
  /** Whether the extent is valid and complete */
  isValid: boolean;
}

/**
 * Utility type for geographic extent that can be null
 */
export type GeographicExtentOrNull = GeographicExtent | null;
