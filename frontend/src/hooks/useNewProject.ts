import { useState } from 'react';
import { useCreateProjectApiV1ProjectsPost } from '../generated/api';
import { formatErrorMessage } from '../utils/errorMessages';
import { useProjectsList } from './useProjectsList';
import { useToast } from './useToast';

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

export function useNewProject() {
  const { handleOpen } = useProjectsList();
  const { mutateAsync: createProject } = useCreateProjectApiV1ProjectsPost();
  const { showError, showSuccess } = useToast();
  const [creating, setCreating] = useState(false);

  const createAndOpen = async (rawName: string, settings?: Record<string, unknown>): Promise<string | null> => {
    const name = rawName.trim();
    const error = validateProjectName(name);
    if (error) return error;

    setCreating(true);
    try {
      await createProject({
        data: {
          name,
          description: name,
          region: { name, bounds: [0, 0, 1, 1], crs: 'EPSG:4326' },
          indicators: [],
          createDirectories: true,
          writeConfigTemplate: true,
          // If backend supports atomic settings, include here
          ...(settings ? { initialSettings: settings } : {}),
        },
      });

      await handleOpen(name);
      showSuccess(`Project "${name}" created and selected successfully!`);
      return null;
    } catch (err) {
      showError(formatErrorMessage(err));
      return 'Failed to create project';
    } finally {
      setCreating(false);
    }
  };

  return { creating, createAndOpen };
}
