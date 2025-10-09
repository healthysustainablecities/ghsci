import { useQueryClient } from '@tanstack/react-query';
import { useMemo } from 'react';
import {
    useDeleteProjectApiV1ProjectsProjectNameDelete,
    useListProjectsApiV1ProjectsGet,
    useReloadSettingsEndpointApiV1SettingsReloadPost,
    useSelectActiveProjectApiV1ProjectsProjectNameSelectPost,
} from '../generated/api';

export interface ProjectItem {
  name: string;
  // other fields might exist, but consumers only need name for now
}

export function useProjectsList() {
  const queryClient = useQueryClient();
  const { data, isLoading, error, refetch } = useListProjectsApiV1ProjectsGet();
  const projects: ProjectItem[] = useMemo(() => (Array.isArray(data) ? data : []), [data]);

  const { mutateAsync: selectProject } = useSelectActiveProjectApiV1ProjectsProjectNameSelectPost();
  const { mutateAsync: reloadSettings } = useReloadSettingsEndpointApiV1SettingsReloadPost();
  const { mutateAsync: deleteProject, isPending: isDeleting } = useDeleteProjectApiV1ProjectsProjectNameDelete({
    mutation: {
      onSuccess: () => {
        refetch();
      },
    },
  });

  const handleOpen = async (projectName: string) => {
    await selectProject({ projectName });
    await reloadSettings();
    await queryClient.refetchQueries({ queryKey: ['/api/v1/settings'] });
    await queryClient.refetchQueries({ queryKey: ['/api/v1/projects/active'] });
  };

  const handleDelete = async (projectName: string) => {
    await deleteProject({ projectName });
  };

  return {
    projects,
    isLoading,
    error,
    refetch,
    isDeleting,
    handleOpen,
    handleDelete,
  };
}
