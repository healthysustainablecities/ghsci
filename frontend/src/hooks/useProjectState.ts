import { useCallback } from 'react';
import { useNavigate } from 'react-router-dom';
import {
    useClearActiveProjectApiV1ProjectsActiveDelete,
    useCreateProjectApiV1ProjectsPost,
    useSelectActiveProjectApiV1ProjectsProjectNameSelectPost,
    type ProjectCreateRequest,
} from '../generated/api';
import { reactQueryClient } from '../lib/queryClient';
import { TaskService } from '../services/TaskService';
import { useProjectTransition } from './useProjectTransition';
import { useToast } from './useToast';

export type CreateProjectPayload = ProjectCreateRequest;

export function useProjectState() {
  const navigate = useNavigate();
  const { withProjectTransition } = useProjectTransition();
  const { showSuccess } = useToast();

  const { mutateAsync: selectProjectMut } = useSelectActiveProjectApiV1ProjectsProjectNameSelectPost();
  const { mutateAsync: clearActiveProjectMut } = useClearActiveProjectApiV1ProjectsActiveDelete();
  const { mutateAsync: createProjectMut } = useCreateProjectApiV1ProjectsPost();

  const syncActiveProjectCache = useCallback(async (name: string) => {
    try {
      reactQueryClient.setQueryData(['/api/v1/projects/active'], { name });
      await reactQueryClient.invalidateQueries({ queryKey: ['/api/v1/projects/active'] });
      await reactQueryClient.refetchQueries({ queryKey: ['/api/v1/projects/active'] });
    } catch {
      // ignore cache sync failures
    }
  }, []);

  const invalidateAfterSwitchSafe = useCallback(async () => {
    try {
      const { invalidateAfterSwitch } = await import('../lib/invalidateAfterProjectSwitch');
      await invalidateAfterSwitch(reactQueryClient);
    } catch {
      // ignore optional helper absence
    }
  }, []);

  const openProject = useCallback(async (projectName: string) => {
    await withProjectTransition('Opening project...', async () => {
      // Tear down SSE and abort in-flight before switching context
      try { TaskService.onProjectSwitch(); } catch {}
      await selectProjectMut({ projectName });
      await syncActiveProjectCache(projectName);
      await invalidateAfterSwitchSafe();
      showSuccess(`Project ${projectName} opened successfully`);
      navigate('/');
      window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName } }));
    });
  }, [selectProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  const closeProject = useCallback(async () => {
    await withProjectTransition('Closing project...', async () => {
      // Tear down SSE and abort in-flight before clearing context
      try { TaskService.onProjectSwitch(); } catch {}
      await clearActiveProjectMut();
      await syncActiveProjectCache('');
      await invalidateAfterSwitchSafe();
      showSuccess('Project closed successfully');
      navigate('/');
      window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName: '' } }));
    });
  }, [clearActiveProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  const createAndOpen = useCallback(async (name: string, payload: CreateProjectPayload) => {
    await withProjectTransition('Creating project...', async () => {
      // Tear down SSE and abort in-flight before creating/opening new project
      try { TaskService.onProjectSwitch(); } catch {}
      try {
        await createProjectMut({ data: payload });
      } catch (e: unknown) {
        // If project already exists, continue to select; otherwise rethrow
        const err = e as { response?: { status?: number; data?: { detail?: string } } };
        const status = err?.response?.status;
        const detail = err?.response?.data?.detail || '';
        if (status === 400 || status === 409) {
          if (typeof detail === 'string' && detail.toLowerCase().includes('already')) {
            // proceed to select existing project
          } else {
            // also proceed on generic exists errors
          }
        } else if (status === 422) {
          // validation error: rethrow to surface in UI
          throw e;
        } else if (status) {
          throw e;
        }
      }
      await selectProjectMut({ projectName: name });
      await syncActiveProjectCache(name);
      await invalidateAfterSwitchSafe();
      showSuccess(`Project ${name} created and activated`);
      navigate('/');
      window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName: name } }));
    });
  }, [createProjectMut, selectProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  return { openProject, closeProject, createAndOpen } as const;
}
