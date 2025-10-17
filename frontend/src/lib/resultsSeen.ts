/**
 * Helpers to persist and read the per-project "results last seen" timestamp.
 * Stored in localStorage using a namespaced key.
 */

const KEY_PREFIX = 'results:lastSeen:';

function getStorageKey(projectName: string): string {
  return `${KEY_PREFIX}${projectName}`;
}

export function getResultsLastSeen(projectName?: string | null): number {
  try {
    if (!projectName) return 0;
    const value = localStorage.getItem(getStorageKey(projectName));
    if (!value) return 0;
    const parsed = parseInt(value, 10);
    return Number.isFinite(parsed) ? parsed : 0;
  } catch {
    return 0;
  }
}

export function setResultsLastSeen(projectName?: string | null, timestamp?: number): void {
  try {
    if (!projectName) return;
    const ts = typeof timestamp === 'number' ? timestamp : Date.now();
    localStorage.setItem(getStorageKey(projectName), String(ts));
  } catch {
    // ignore storage errors
  }
}

export function clearResultsLastSeen(projectName?: string | null): void {
  try {
    if (!projectName) return;
    localStorage.removeItem(getStorageKey(projectName));
  } catch {
    // ignore storage errors
  }
}
