export const formatFileError = (
  error: any,
  context: 'polygon' | 'vector' | 'raster' | 'generic' = 'generic'
): string => {
  const status = (error as any)?.response?.status;

  switch (status) {
    case 404:
      return 'File not found. Please check that the file exists in your project directory.';
    case 403:
      return 'Access denied. You do not have permission to access this file.';
    case 400:
      if (context === 'polygon') {
        return 'Invalid file format. Please select a valid GeoJSON, GeoPackage, or Parquet file.';
      }
      return 'Invalid file format. Please check the file type and try again.';
    case 422:
      return 'File format error. The file could not be parsed as a valid vector file.';
    case 500:
      return 'Server error while loading the file. Please try again or check the file format.';
    default:
      break;
  }

  const message = (error as any)?.message ?? '';
  if (message.toLowerCase().includes('network')) {
    return 'Network error. Please check your connection and try again.';
  }
  if (message.toLowerCase().includes('timeout')) {
    return 'Request timed out. The file may be too large or the server is not responding.';
  }
  return message ? `Error loading file: ${message}` : 'Unable to load file. Please verify the file path and format.';
};

export const formatGeometryValidationError = (context: 'polygon' | 'generic'): string => {
  if (context === 'polygon') {
    return 'File does not contain valid polygon geometry. Please select a file with Polygon or MultiPolygon features.';
  }
  return 'File does not contain valid geometry data.';
};
