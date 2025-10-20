/**
 * Type Guards
 *
 * Comprehensive type guard functions to replace unsafe type assertions
 * and improve type safety across the application.
 */

// ============================================================================
// Basic Type Guards
// ============================================================================

export function isString(value: unknown): value is string {
  return typeof value === 'string';
}

export function isNumber(value: unknown): value is number {
  return typeof value === 'number' && !isNaN(value);
}

export function isBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean';
}

export function isFunction(value: unknown): value is Function {
  return typeof value === 'function';
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

export function isArray(value: unknown): value is unknown[] {
  return Array.isArray(value);
}

export function isNull(value: unknown): value is null {
  return value === null;
}

export function isUndefined(value: unknown): value is undefined {
  return value === undefined;
}

export function isNullish(value: unknown): value is null | undefined {
  return value === null || value === undefined;
}

export function isNotNullish<T>(value: T | null | undefined): value is T {
  return value !== null && value !== undefined;
}

// ============================================================================
// API Response Type Guards
// ============================================================================

export function isApiError(value: unknown): value is { error: string; message?: string } {
  return isObject(value) && 'error' in value && isString(value.error);
}

export function isApiSuccess<T>(value: unknown): value is { data: T; success: true } {
  return isObject(value) && 'success' in value && value.success === true && 'data' in value;
}

export function isPaginatedResponse<T>(value: unknown): value is {
  items: T[];
  total: number;
  page: number;
  per_page: number;
} {
  return (
    isObject(value) &&
    'items' in value &&
    isArray(value.items) &&
    'total' in value &&
    isNumber(value.total) &&
    'page' in value &&
    isNumber(value.page) &&
    'per_page' in value &&
    isNumber(value.per_page)
  );
}

// ============================================================================
// Job/Task Type Guards
// ============================================================================

export function isJobStatus(value: unknown): value is 'pending' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled' | 'error' {
  return isString(value) && ['pending', 'queued', 'running', 'completed', 'failed', 'cancelled', 'error'].includes(value);
}

export function isJobResponse(value: unknown): value is {
  id: string;
  status: string;
  createdAt: string;
  [key: string]: unknown;
} {
  return (
    isObject(value) &&
    'id' in value &&
    isString(value.id) &&
    'status' in value &&
    isString(value.status) &&
    'createdAt' in value &&
    isString(value.createdAt)
  );
}

export function isJobEvent(value: unknown): value is {
  jobId: string;
  type: 'progress' | 'status' | 'log' | 'heartbeat' | 'error';
  data: Record<string, unknown>;
  timestamp: string;
} {
  return (
    isObject(value) &&
    'jobId' in value &&
    isString(value.jobId) &&
    'type' in value &&
    isString(value.type) &&
    ['progress', 'status', 'log', 'heartbeat', 'error'].includes(value.type) &&
    'data' in value &&
    isObject(value.data) &&
    'timestamp' in value &&
    isString(value.timestamp)
  );
}

// ============================================================================
// Geographic Type Guards
// ============================================================================

export function isCoordinate(value: unknown): value is [number, number] {
  return isArray(value) && value.length === 2 && isNumber(value[0]) && isNumber(value[1]);
}

export function isBoundingBox(value: unknown): value is [[number, number], [number, number]] {
  return (
    isArray(value) &&
    value.length === 2 &&
    isCoordinate(value[0]) &&
    isCoordinate(value[1])
  );
}

export function isGeoJSON(value: unknown): value is {
  type: 'Feature' | 'FeatureCollection' | 'Point' | 'LineString' | 'Polygon' | 'MultiPoint' | 'MultiLineString' | 'MultiPolygon' | 'GeometryCollection';
  coordinates?: unknown;
  features?: unknown[];
  geometry?: unknown;
  properties?: Record<string, unknown>;
} {
  return (
    isObject(value) &&
    'type' in value &&
    isString(value.type) &&
    ['Feature', 'FeatureCollection', 'Point', 'LineString', 'Polygon', 'MultiPoint', 'MultiLineString', 'MultiPolygon', 'GeometryCollection'].includes(value.type)
  );
}

export function isCRS(value: unknown): value is string {
  return isString(value) && value.startsWith('EPSG:');
}

// ============================================================================
// File Type Guards
// ============================================================================

export function isFile(value: unknown): value is File {
  return value instanceof File;
}

export function isBlob(value: unknown): value is Blob {
  return value instanceof Blob;
}

export function isFileWithPath(value: unknown): value is File & { path?: string } {
  return isFile(value) && ('path' in value || true);
}

export function isImageFile(value: unknown): value is File {
  return isFile(value) && value.type.startsWith('image/');
}

export function isCSVFile(value: unknown): value is File {
  return isFile(value) && (value.type === 'text/csv' || value.name.endsWith('.csv'));
}

export function isGeoJSONFile(value: unknown): value is File {
  return isFile(value) && (value.type === 'application/geo+json' || value.name.endsWith('.geojson'));
}

// ============================================================================
// Form Data Type Guards
// ============================================================================

export function isFormData(value: unknown): value is FormData {
  return value instanceof FormData;
}

export function isURLSearchParams(value: unknown): value is URLSearchParams {
  return value instanceof URLSearchParams;
}

// ============================================================================
// React Type Guards
// ============================================================================

export function isReactElement(value: unknown): value is React.ReactElement {
  return isObject(value) && 'type' in value && 'props' in value;
}

export function isReactNode(value: unknown): value is React.ReactNode {
  return (
    value === null ||
    value === undefined ||
    isString(value) ||
    isNumber(value) ||
    isBoolean(value) ||
    isReactElement(value) ||
    isArray(value)
  );
}

// ============================================================================
// Error Type Guards
// ============================================================================

export function isError(value: unknown): value is Error {
  return value instanceof Error;
}

export function isErrorWithMessage(value: unknown): value is Error & { message: string } {
  return isError(value) && 'message' in value && isString(value.message);
}

export function isErrorWithCode(value: unknown): value is Error & { code: string | number } {
  return isError(value) && 'code' in value && (isString(value.code) || isNumber(value.code));
}

// ============================================================================
// Network Type Guards
// ============================================================================

export function isAbortError(value: unknown): value is Error & { name: 'AbortError' } {
  return isError(value) && value.name === 'AbortError';
}

export function isNetworkError(value: unknown): value is Error & { code?: string } {
  return isError(value) && (
    value.message.includes('Network Error') ||
    value.message.includes('fetch') ||
    value.message.includes('timeout') ||
    (isString(value.code) && ['ENOTFOUND', 'ECONNREFUSED', 'ETIMEDOUT'].includes(value.code))
  );
}

// ============================================================================
// Utility Type Guards
// ============================================================================

export function hasProperty<K extends string>(
  value: unknown,
  key: K
): value is Record<K, unknown> {
  return isObject(value) && key in value;
}

export function hasProperties<K extends string>(
  value: unknown,
  keys: K[]
): value is Record<K, unknown> {
  return isObject(value) && keys.every(key => key in value);
}

export function isNonEmptyString(value: unknown): value is string {
  return isString(value) && value.length > 0;
}

export function isNonEmptyArray<T>(value: unknown): value is T[] {
  return isArray(value) && value.length > 0;
}

export function isPositiveNumber(value: unknown): value is number {
  return isNumber(value) && value > 0;
}

export function isNonNegativeNumber(value: unknown): value is number {
  return isNumber(value) && value >= 0;
}

export function isInteger(value: unknown): value is number {
  return isNumber(value) && Number.isInteger(value);
}

export function isFiniteNumber(value: unknown): value is number {
  return isNumber(value) && isFinite(value);
}

// ============================================================================
// Complex Type Guards
// ============================================================================

export function isRecord<K extends string, V>(
  value: unknown,
  keyGuard: (key: unknown) => key is K,
  valueGuard: (val: unknown) => val is V
): value is Record<K, V> {
  return isObject(value) && Object.entries(value).every(([key, val]) => keyGuard(key) && valueGuard(val));
}

export function isArrayOf<T>(
  value: unknown,
  guard: (item: unknown) => item is T
): value is T[] {
  return isArray(value) && value.every(guard);
}

export function isTuple<T extends unknown[]>(
  value: unknown,
  guards: { [K in keyof T]: (val: unknown) => val is T[K] }
): value is T {
  return isArray(value) && value.length === guards.length && guards.every((guard, index) => guard(value[index]));
}

// ============================================================================
// Type Assertion Helpers
// ============================================================================

export function assertIsString(value: unknown, message?: string): asserts value is string {
  if (!isString(value)) {
    throw new Error(message || `Expected string, got ${typeof value}`);
  }
}

export function assertIsNumber(value: unknown, message?: string): asserts value is number {
  if (!isNumber(value)) {
    throw new Error(message || `Expected number, got ${typeof value}`);
  }
}

export function assertIsObject(value: unknown, message?: string): asserts value is Record<string, unknown> {
  if (!isObject(value)) {
    throw new Error(message || `Expected object, got ${typeof value}`);
  }
}

export function assertIsArray<T>(value: unknown, message?: string): asserts value is T[] {
  if (!isArray(value)) {
    throw new Error(message || `Expected array, got ${typeof value}`);
  }
}

export function assertIsError(value: unknown, message?: string): asserts value is Error {
  if (!isError(value)) {
    throw new Error(message || `Expected Error, got ${typeof value}`);
  }
}
