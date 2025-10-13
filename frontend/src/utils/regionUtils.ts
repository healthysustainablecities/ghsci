/**
 * Utility functions for region name handling and sanitization
 */

/**
 * Sanitize region name for consistent comparison
 * Matches the backend sanitize_directory_name function exactly
 * Converts "Las Palmas" -> "las_palmas" to match path format
 */
export function sanitizeRegionName(region: string): string {
  // Convert to lowercase
  let sanitized = region.toLowerCase();

  // Replace spaces and commas with underscores
  sanitized = sanitized.replace(/[\s,]+/g, '_');

  // Remove any other problematic characters (keep only word chars, hyphens, underscores, dots)
  sanitized = sanitized.replace(/[^\w\-_.]/g, '');

  // Remove multiple consecutive underscores
  sanitized = sanitized.replace(/_+/g, '_');

  // Remove leading/trailing underscores
  sanitized = sanitized.replace(/^_+|_+$/g, '');

  // Ensure it's not empty
  return sanitized || 'default';
}

/**
 * Extract region from result path or metadata
 * This function is shared between components for consistent region extraction
 */
export function getRegionFromResult(result: { path: string; metadata?: Record<string, unknown> }): string {
  // Try metadata first
  if (result.metadata?.region && typeof result.metadata.region === 'string') {
    return result.metadata.region;
  }

  // Fallback to path analysis (e.g., "output/las_palmas/indicators/...")
  const pathParts = result.path.replace(/\\/g, '/').split('/');
  const outputIndex = pathParts.findIndex(part => part === 'output');
  if (outputIndex !== -1 && pathParts[outputIndex + 1]) {
    return pathParts[outputIndex + 1];
  }

  return 'Unknown';
}
