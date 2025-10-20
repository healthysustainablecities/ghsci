/**
 * Date Formatting Utilities
 *
 * Consolidated date and time formatting functions to eliminate duplication
 */

/**
 * Format a timestamp to a localized string
 */
export function formatTimestamp(
  ts: number | string | null | undefined,
  locale?: string
): string {
  if (!ts) return '-';
  try {
    const date = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts);
    return date.toLocaleString(locale);
  } catch (error) {
    console.error('Error formatting timestamp:', ts, error);
    return '-';
  }
}

/**
 * Format duration between two timestamps
 */
export function formatDuration(
  start?: number | string | null,
  end?: number | string | null,
  format: 'short' | 'long' = 'short'
): string {
  if (!start) return '-';

  const startTime = typeof start === 'number' ? start : new Date(start).getTime() / 1000;
  const endTime = end
    ? typeof end === 'number'
      ? end
      : new Date(end).getTime() / 1000
    : Date.now() / 1000;

  const durationSeconds = endTime - startTime;

  if (durationSeconds < 1) {
    return `${Math.round(durationSeconds * 1000)}ms`;
  }

  const whole = Math.round(durationSeconds);

  if (format === 'long') {
    if (whole < 60) return `${whole} second${whole !== 1 ? 's' : ''}`;
    if (whole < 3600) {
      const minutes = Math.round(whole / 60);
      return `${minutes} minute${minutes !== 1 ? 's' : ''}`;
    }
    const hours = Math.floor(whole / 3600);
    const minutes = Math.round((whole % 3600) / 60);
    return `${hours} hour${hours !== 1 ? 's' : ''} ${minutes} minute${minutes !== 1 ? 's' : ''}`;
  }

  // Short format (default)
  if (whole < 60) return `${whole}s`;
  if (whole < 3600) return `${Math.round(whole / 60)}m`;
  return `${Math.round(whole / 3600)}h ${Math.round((whole % 3600) / 60)}m`;
}

/**
 * Format a date as relative time (e.g., "2 hours ago", "in 3 days")
 */
export function formatRelativeTime(date: Date | string | number): string {
  const now = new Date();
  const targetDate = typeof date === 'string' || typeof date === 'number' ? new Date(date) : date;

  const diffInSeconds = Math.floor((now.getTime() - targetDate.getTime()) / 1000);

  if (diffInSeconds < 60) {
    return diffInSeconds <= 0 ? 'just now' : `${diffInSeconds} second${diffInSeconds !== 1 ? 's' : ''} ago`;
  }

  const diffInMinutes = Math.floor(diffInSeconds / 60);
  if (diffInMinutes < 60) {
    return `${diffInMinutes} minute${diffInMinutes !== 1 ? 's' : ''} ago`;
  }

  const diffInHours = Math.floor(diffInMinutes / 60);
  if (diffInHours < 24) {
    return `${diffInHours} hour${diffInHours !== 1 ? 's' : ''} ago`;
  }

  const diffInDays = Math.floor(diffInHours / 24);
  if (diffInDays < 30) {
    return `${diffInDays} day${diffInDays !== 1 ? 's' : ''} ago`;
  }

  const diffInMonths = Math.floor(diffInDays / 30);
  if (diffInMonths < 12) {
    return `${diffInMonths} month${diffInMonths !== 1 ? 's' : ''} ago`;
  }

  const diffInYears = Math.floor(diffInMonths / 12);
  return `${diffInYears} year${diffInYears !== 1 ? 's' : ''} ago`;
}

/**
 * Format file size in human-readable format
 */
export function formatFileSize(bytes: number): string {
  if (bytes === 0) return '0 Bytes';

  const k = 1024;
  const sizes = ['Bytes', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));

  return `${parseFloat((bytes / Math.pow(k, i)).toFixed(2))} ${sizes[i]}`;
}
