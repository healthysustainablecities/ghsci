import { useMemo } from 'react';
import { useGetActiveProjectEndpointApiV1ProjectsActiveGet } from '../generated/api';

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function extractActiveProjectName(value: unknown): string {
  if (typeof value === 'string') return value;
  if (isRecord(value)) {
    const name = value.name;
    if (typeof name === 'string' && name.length > 0) return name as string;
    const message = value.message;
    if (typeof message === 'string' && message.length > 0) return message as string;
    if ('data' in value) return extractActiveProjectName((value as Record<string, unknown>).data);
  }
  // Return empty string when no project is active or data not ready
  return '';
}

export function useActiveProjectName(): string {
  const { data } = useGetActiveProjectEndpointApiV1ProjectsActiveGet();
  return useMemo(() => extractActiveProjectName(data), [data]);
}
