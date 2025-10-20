import { useMemo } from 'react';
import {
    useDeleteProjectApiV1ProjectsProjectNameDelete,
    useListProjectsApiV1ProjectsGet,
} from '../generated/api';
import { useProjectState } from './useProjectState';

export interface ProjectItem {
  name: string;
  // other fields might exist, but consumers only need name for now
}

export function useProjectsList() {
  const { data, isLoading, error, refetch } = useListProjectsApiV1ProjectsGet();
  const projects: ProjectItem[] = useMemo(() => (Array.isArray(data) ? data : []), [data]);

  const { openProject } = useProjectState();
  const { mutateAsync: deleteProject, isPending: isDeleting } = useDeleteProjectApiV1ProjectsProjectNameDelete({
    mutation: {
      onSuccess: () => {
        refetch();
      },
    },
  });

  const handleOpen = async (projectName: string) => {
    await openProject(projectName);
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
