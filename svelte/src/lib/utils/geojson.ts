/**
 * GeoJSON utility functions for parsing and validating GeoJSON data
 */

/**
 * Type guard to check if object is valid GeoJSON
 * @param obj - Object to validate
 * @returns true if object has valid GeoJSON structure
 */
export function isValidGeoJSON(obj: unknown): boolean {
	if (!obj || typeof obj !== 'object') return false;

	const geojson = obj as any;
	const validTypes = [
		'Point',
		'MultiPoint',
		'LineString',
		'MultiLineString',
		'Polygon',
		'MultiPolygon',
		'GeometryCollection',
		'Feature',
		'FeatureCollection'
	];

	return 'type' in geojson && validTypes.includes(geojson.type);
}

/**
 * Extract CRS from GeoJSON object
 * Handles both legacy "crs" property and modern approaches
 * Normalizes to readable EPSG format
 *
 * @param geojson - GeoJSON object to extract CRS from
 * @returns Normalized CRS string (defaults to 'EPSG:4326')
 */
export function extractCRS(geojson: any): string {
	let crsString: string | null = null;

	// Check for explicit CRS property (legacy GeoJSON spec)
	if (geojson.crs) {
		if (typeof geojson.crs === 'string') {
			crsString = geojson.crs;
		} else if (geojson.crs.properties?.name) {
			crsString = geojson.crs.properties.name;
		}
	}

	// If we found a CRS string, normalize it
	if (crsString && typeof crsString === 'string') {
		// Handle EPSG formats
		// "urn:ogc:def:crs:EPSG::4326" -> "EPSG:4326"
		// "EPSG::4326" -> "EPSG:4326"
		const epsgMatch = crsString.match(/EPSG::?(\d+)/i);
		if (epsgMatch) {
			return `EPSG:${epsgMatch[1]}`;
		}

		// Handle OGC CRS84 (equivalent to EPSG:4326 with lon/lat order)
		// "urn:ogc:def:crs:OGC:1.3:CRS84" -> "EPSG:4326"
		if (crsString.includes('CRS84')) {
			return 'EPSG:4326';
		}

		// Handle other OGC formats
		// "urn:ogc:def:crs:OGC::CRS84" -> "EPSG:4326"
		const ogcMatch = crsString.match(/OGC:[^:]*:CRS84/i);
		if (ogcMatch) {
			return 'EPSG:4326';
		}

		// If it's already in EPSG format, return as-is
		if (crsString.startsWith('EPSG:')) {
			return crsString;
		}

		// For any other unrecognized format, try to extract any EPSG-like code
		const genericEpsgMatch = crsString.match(/(\d{4,5})$/);
		if (genericEpsgMatch) {
			return `EPSG:${genericEpsgMatch[1]}`;
		}

		// If we can't parse it, return the original string
		return crsString;
	}

	// Default to WGS84 (standard for GeoJSON without CRS)
	return 'EPSG:4326';
}
