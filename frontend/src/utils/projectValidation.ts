/**
 * Project name validation utilities
 */

export function validateProjectName(name: string): string | null {
  if (!name.trim()) return 'Project name is required';
  if (name !== name.toLowerCase()) return 'Project name must be lowercase';
  if (name.includes(' ')) return 'Project name cannot contain spaces';
  if (!/^[a-z0-9-]+$/.test(name)) return 'Project name can only contain lowercase letters, numbers, and hyphens';
  if (name.startsWith('-') || name.endsWith('-')) return 'Project name cannot start or end with a hyphen';
  if (name.length < 2) return 'Project name must be at least 2 characters';
  if (name.length > 50) return 'Project name must be less than 50 characters';
  return null;
}
