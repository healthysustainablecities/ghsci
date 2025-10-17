export function isSafeHttpUrl(value: string, allowedHosts?: string[]): boolean {
  try {
    const parsed = new URL(value);
    const isHttp = parsed.protocol === 'http:' || parsed.protocol === 'https:';
    if (!isHttp) return false;
    if (allowedHosts && allowedHosts.length > 0) {
      return allowedHosts.includes(parsed.hostname);
    }
    return true;
  } catch {
    return false;
  }
}

export function assertSafeHttpUrl(value: string, allowedHosts?: string[]): string {
  if (!isSafeHttpUrl(value, allowedHosts)) {
    throw new Error('Invalid or unsafe URL');
  }
  return value;
}
