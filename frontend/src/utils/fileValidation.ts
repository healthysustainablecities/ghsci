/**
 * Geometry validation helpers for GeoJSON-like data
 */

export const validatePolygonGeometry = (data: any): boolean => {
  if (!data) return false;

  // FeatureCollection
  if (data.type === 'FeatureCollection' && Array.isArray(data.features)) {
    return data.features.some((feat: any) => {
      const t = feat?.geometry?.type;
      return t === 'Polygon' || t === 'MultiPolygon';
    });
  }

  // Feature
  if (data.type === 'Feature') {
    const t = data?.geometry?.type;
    return t === 'Polygon' || t === 'MultiPolygon';
  }

  // Raw geometry
  return data.type === 'Polygon' || data.type === 'MultiPolygon';
};

export const validateGeoJsonGeometry = (data: any): boolean => {
  if (!data) return false;
  const validTypes = new Set([
    'Point',
    'LineString',
    'Polygon',
    'MultiPoint',
    'MultiLineString',
    'MultiPolygon',
    'GeometryCollection',
  ]);

  if (data.type === 'FeatureCollection' && Array.isArray(data.features)) {
    return data.features.some((feat: any) => validTypes.has(feat?.geometry?.type));
  }

  if (data.type === 'Feature') {
    return validTypes.has(data?.geometry?.type);
  }

  return validTypes.has(data?.type);
};
