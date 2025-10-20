/**
 * Spatial Utilities
 *
 * Utilities for spatial web applications including CRS handling,
 * coordinate transformations, and spatial data validation.
 */

import { CRS } from '../constants/app';

// ============================================================================
// Coordinate Reference System (CRS) Utilities
// ============================================================================

export interface CRSInfo {
  code: string;
  name: string;
  proj4: string;
  bounds: [[number, number], [number, number]];
  unit: 'degrees' | 'meters';
}

export const CRS_REGISTRY: Record<string, CRSInfo> = {
  [CRS.WGS84]: {
    code: 'EPSG:4326',
    name: 'WGS 84',
    proj4: '+proj=longlat +datum=WGS84 +no_defs',
    bounds: [[-180, -90], [180, 90]],
    unit: 'degrees',
  },
  [CRS.WEB_MERCATOR]: {
    code: 'EPSG:3857',
    name: 'Web Mercator',
    proj4: '+proj=merc +a=6378137 +b=6378137 +lat_ts=0.0 +lon_0=0.0 +x_0=0.0 +y_0=0 +k=1.0 +units=m +nadgrids=@null +wktext +no_defs',
    bounds: [[-20037508.34, -20037508.34], [20037508.34, 20037508.34]],
    unit: 'meters',
  },
  [CRS.UTM_ZONE_32N]: {
    code: 'EPSG:32632',
    name: 'UTM Zone 32N',
    proj4: '+proj=utm +zone=32 +datum=WGS84 +units=m +no_defs',
    bounds: [[0, 0], [1000000, 1000000]], // Approximate
    unit: 'meters',
  },
  [CRS.UTM_ZONE_33N]: {
    code: 'EPSG:32633',
    name: 'UTM Zone 33N',
    proj4: '+proj=utm +zone=33 +datum=WGS84 +units=m +no_defs',
    bounds: [[0, 0], [1000000, 1000000]], // Approximate
    unit: 'meters',
  },
};

/**
 * Get CRS information by code
 */
export function getCRSInfo(code: string): CRSInfo | null {
  return CRS_REGISTRY[code] || null;
}

/**
 * Check if a CRS code is supported
 */
export function isSupportedCRS(code: string): boolean {
  return code in CRS_REGISTRY;
}

/**
 * Get all supported CRS codes
 */
export function getSupportedCRSCodes(): string[] {
  return Object.keys(CRS_REGISTRY);
}

// ============================================================================
// Coordinate Transformation Utilities
// ============================================================================

export interface Coordinate {
  x: number;
  y: number;
}

export interface BoundingBox {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

/**
 * Convert degrees to meters (approximate)
 */
export function degreesToMeters(degrees: number, latitude = 0): number {
  const earthRadius = 6378137; // meters
  return degrees * (Math.PI / 180) * earthRadius * Math.cos(latitude * Math.PI / 180);
}

/**
 * Convert meters to degrees (approximate)
 */
export function metersToDegrees(meters: number, latitude = 0): number {
  const earthRadius = 6378137; // meters
  return meters / ((Math.PI / 180) * earthRadius * Math.cos(latitude * Math.PI / 180));
}

/**
 * Calculate distance between two points in meters (Haversine formula)
 */
export function calculateDistance(
  point1: [number, number],
  point2: [number, number]
): number {
  const [lon1, lat1] = point1;
  const [lon2, lat2] = point2;

  const R = 6378137; // Earth's radius in meters
  const dLat = (lat2 - lat1) * Math.PI / 180;
  const dLon = (lon2 - lon1) * Math.PI / 180;

  const a = Math.sin(dLat / 2) * Math.sin(dLat / 2) +
    Math.cos(lat1 * Math.PI / 180) * Math.cos(lat2 * Math.PI / 180) *
    Math.sin(dLon / 2) * Math.sin(dLon / 2);

  const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));

  return R * c;
}

/**
 * Calculate bounding box from center point and radius
 */
export function calculateBoundingBox(
  center: [number, number],
  radiusMeters: number
): BoundingBox {
  const [lon, lat] = center;
  const latDelta = metersToDegrees(radiusMeters, lat);
  const lonDelta = metersToDegrees(radiusMeters, 0);

  return {
    minX: lon - lonDelta,
    minY: lat - latDelta,
    maxX: lon + lonDelta,
    maxY: lat + latDelta,
  };
}

// ============================================================================
// Spatial Data Validation
// ============================================================================

/**
 * Validate coordinate bounds
 */
export function validateCoordinateBounds(
  coordinate: [number, number],
  crs: string = CRS.WGS84
): boolean {
  const crsInfo = getCRSInfo(crs);
  if (!crsInfo) return false;

  const [x, y] = coordinate;
  const [[minX, minY], [maxX, maxY]] = crsInfo.bounds;

  return x >= minX && x <= maxX && y >= minY && y <= maxY;
}

/**
 * Validate GeoJSON geometry
 */
export function validateGeoJSONGeometry(geometry: unknown): boolean {
  if (!geometry || typeof geometry !== 'object') return false;

  const geom = geometry as Record<string, unknown>;

  if (!('type' in geom) || typeof geom.type !== 'string') return false;
  if (!('coordinates' in geom)) return false;

  const validTypes = [
    'Point', 'LineString', 'Polygon', 'MultiPoint',
    'MultiLineString', 'MultiPolygon', 'GeometryCollection',
  ];

  return validTypes.includes(geom.type);
}

/**
 * Validate GeoJSON feature
 */
export function validateGeoJSONFeature(feature: unknown): boolean {
  if (!feature || typeof feature !== 'object') return false;

  const feat = feature as Record<string, unknown>;

  if (feat.type !== 'Feature') return false;
  if (!('geometry' in feat)) return false;
  if (!('properties' in feat)) return false;

  return validateGeoJSONGeometry(feat.geometry);
}

/**
 * Validate GeoJSON feature collection
 */
export function validateGeoJSONFeatureCollection(collection: unknown): boolean {
  if (!collection || typeof collection !== 'object') return false;

  const coll = collection as Record<string, unknown>;

  if (coll.type !== 'FeatureCollection') return false;
  if (!('features' in coll) || !Array.isArray(coll.features)) return false;

  return coll.features.every(validateGeoJSONFeature);
}

// ============================================================================
// Spatial Data Processing
// ============================================================================

/**
 * Calculate geometry bounds
 */
export function calculateGeometryBounds(geometry: GeoJSON.Geometry): BoundingBox | null {
  if (geometry.type === 'Point') {
    const [x, y] = geometry.coordinates;
    return { minX: x, minY: y, maxX: x, maxY: y };
  }

  if (geometry.type === 'LineString' || geometry.type === 'MultiPoint') {
    const coords = geometry.coordinates as [number, number][];
    if (coords.length === 0) return null;

    let minX = coords[0][0];
    let minY = coords[0][1];
    let maxX = coords[0][0];
    let maxY = coords[0][1];

    for (const [x, y] of coords) {
      minX = Math.min(minX, x);
      minY = Math.min(minY, y);
      maxX = Math.max(maxX, x);
      maxY = Math.max(maxY, y);
    }

    return { minX, minY, maxX, maxY };
  }

  if (geometry.type === 'Polygon' || geometry.type === 'MultiLineString') {
    const rings = geometry.coordinates as [number, number][][];
    if (rings.length === 0) return null;

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;

    for (const ring of rings) {
      for (const [x, y] of ring) {
        minX = Math.min(minX, x);
        minY = Math.min(minY, y);
        maxX = Math.max(maxX, x);
        maxY = Math.max(maxY, y);
      }
    }

    return { minX, minY, maxX, maxY };
  }

  if (geometry.type === 'MultiPolygon') {
    const polygons = geometry.coordinates as [number, number][][][];
    if (polygons.length === 0) return null;

    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;

    for (const polygon of polygons) {
      for (const ring of polygon) {
        for (const [x, y] of ring) {
          minX = Math.min(minX, x);
          minY = Math.min(minY, y);
          maxX = Math.max(maxX, x);
          maxY = Math.max(maxY, y);
        }
      }
    }

    return { minX, minY, maxX, maxY };
  }

  return null;
}

/**
 * Calculate geometry area (approximate)
 */
export function calculateGeometryArea(geometry: GeoJSON.Geometry): number {
  // This is a simplified area calculation
  // For production use, consider using a proper geospatial library like Turf.js

  if (geometry.type === 'Point' || geometry.type === 'LineString' || geometry.type === 'MultiPoint') {
    return 0;
  }

  const bounds = calculateGeometryBounds(geometry);
  if (!bounds) return 0;

  const width = bounds.maxX - bounds.minX;
  const height = bounds.maxY - bounds.minY;

  return width * height;
}

// ============================================================================
// Map Performance Utilities
// ============================================================================

/**
 * Calculate appropriate zoom level for bounding box
 */
export function calculateZoomLevel(
  bounds: BoundingBox,
  mapSize: { width: number; height: number }
): number {
  const latDiff = bounds.maxY - bounds.minY;
  const lonDiff = bounds.maxX - bounds.minX;

  const latZoom = Math.log2(360 / latDiff);
  const lonZoom = Math.log2(360 / lonDiff);

  return Math.min(latZoom, lonZoom, 20); // Cap at zoom level 20
}

/**
 * Calculate tile coordinates for a point
 */
export function pointToTile(
  point: [number, number],
  zoom: number
): [number, number] {
  const [lon, lat] = point;
  const x = Math.floor((lon + 180) / 360 * Math.pow(2, zoom));
  const y = Math.floor((1 - Math.log(Math.tan(lat * Math.PI / 180) + 1 / Math.cos(lat * Math.PI / 180)) / Math.PI) / 2 * Math.pow(2, zoom));

  return [x, y];
}

/**
 * Calculate tile bounds
 */
export function tileToBounds(
  tile: [number, number],
  zoom: number
): BoundingBox {
  const [x, y] = tile;
  const n = Math.pow(2, zoom);

  const lonMin = (x / n) * 360 - 180;
  const lonMax = ((x + 1) / n) * 360 - 180;
  const latMin = Math.atan(Math.sinh(Math.PI * (1 - 2 * (y + 1) / n))) * 180 / Math.PI;
  const latMax = Math.atan(Math.sinh(Math.PI * (1 - 2 * y / n))) * 180 / Math.PI;

  return {
    minX: lonMin,
    minY: latMin,
    maxX: lonMax,
    maxY: latMax,
  };
}

// ============================================================================
// Spatial Metadata
// ============================================================================

export interface SpatialMetadata {
  crs: string;
  bounds: BoundingBox;
  featureCount: number;
  geometryTypes: string[];
  properties: string[];
  lastModified: Date;
}

/**
 * Generate spatial metadata for GeoJSON data
 */
export function generateSpatialMetadata(
  data: GeoJSON.FeatureCollection,
  crs: string = CRS.WGS84
): SpatialMetadata {
  const bounds = data.features.reduce<BoundingBox | null>((acc, feature) => {
    const featureBounds = calculateGeometryBounds(feature.geometry);
    if (!featureBounds) return acc;

    if (!acc) return featureBounds;

    return {
      minX: Math.min(acc.minX, featureBounds.minX),
      minY: Math.min(acc.minY, featureBounds.minY),
      maxX: Math.max(acc.maxX, featureBounds.maxX),
      maxY: Math.max(acc.maxY, featureBounds.maxY),
    };
  }, null) || { minX: 0, minY: 0, maxX: 0, maxY: 0 };

  const geometryTypes = [...new Set(data.features.map(f => f.geometry.type))];
  const properties = [...new Set(data.features.flatMap(f => Object.keys(f.properties || {})))];

  return {
    crs,
    bounds,
    featureCount: data.features.length,
    geometryTypes,
    properties,
    lastModified: new Date(),
  };
}
