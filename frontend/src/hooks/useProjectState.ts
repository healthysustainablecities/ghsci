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
import { Logger } from '../utils/logger';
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
    try {
      await withProjectTransition('Opening project...', async () => {
        // Tear down SSE and abort in-flight before switching context
        try {
          TaskService.onProjectSwitch();
        } catch (error) {
          Logger.warn('Failed to tear down SSE before project switch', {
            component: 'useProjectState',
            action: 'openProject',
            projectName,
            error: error instanceof Error ? error.message : String(error),
          });
        }

        // Critical operation - must handle error
        await selectProjectMut({ projectName });
        await syncActiveProjectCache(projectName);
        await invalidateAfterSwitchSafe();
        showSuccess(`Project '${projectName}' opened successfully`);
        navigate('/');
        window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName } }));
      });
    } catch (error) {
      Logger.error('Failed to open project', error, {
        component: 'useProjectState',
        action: 'openProject',
        projectName,
      });
      throw error; // Re-throw to let the UI handle it
    }
  }, [selectProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  const closeProject = useCallback(async () => {
    try {
      await withProjectTransition('Closing project...', async () => {
        // Tear down SSE and abort in-flight before clearing context
        try {
          TaskService.onProjectSwitch();
        } catch (error) {
          Logger.warn('Failed to tear down SSE before project close', {
            component: 'useProjectState',
            action: 'closeProject',
            error: error instanceof Error ? error.message : String(error),
          });
        }

        // Critical operation - must handle error
        await clearActiveProjectMut();
        await syncActiveProjectCache('');
        await invalidateAfterSwitchSafe();
        showSuccess('Project closed successfully');
        navigate('/');
        window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName: '' } }));
      });
    } catch (error) {
      Logger.error('Failed to close project', error, {
        component: 'useProjectState',
        action: 'closeProject',
      });
      throw error; // Re-throw to let the UI handle it
    }
  }, [clearActiveProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  const createAndOpen = useCallback(async (name: string, payload: CreateProjectPayload) => {
    try {
      await withProjectTransition('Creating project...', async () => {
        // Tear down SSE and abort in-flight before creating/opening new project
        try {
          TaskService.onProjectSwitch();
        } catch (error) {
          Logger.warn('Failed to tear down SSE before project creation', {
            component: 'useProjectState',
            action: 'createAndOpen',
            projectName: name,
            error: error instanceof Error ? error.message : String(error),
          });
        }

        try {
          await createProjectMut({ data: payload });
        } catch (e: unknown) {
          // If project already exists, continue to select; otherwise rethrow
          const err = e as { response?: { status?: number; data?: { detail?: string } } };
          const status = err?.response?.status;
          const detail = err?.response?.data?.detail || '';
          if (status === 400 || status === 409) {
            if (typeof detail === 'string' && detail.toLowerCase().includes('already')) {
              Logger.info('Project already exists, proceeding to select', {
                component: 'useProjectState',
                action: 'createAndOpen',
                projectName: name,
                status,
              });
              // proceed to select existing project
            } else {
              Logger.info('Project creation failed with generic exists error, proceeding to select', {
                component: 'useProjectState',
                action: 'createAndOpen',
                projectName: name,
                status,
              });
              // also proceed on generic exists errors
            }
          } else if (status === 422) {
            // validation error: rethrow to surface in UI
            Logger.error('Project creation failed with validation error', e, {
              component: 'useProjectState',
              action: 'createAndOpen',
              projectName: name,
              status,
            });
            throw e;
          } else if (status) {
            Logger.error('Project creation failed with server error', e, {
              component: 'useProjectState',
              action: 'createAndOpen',
              projectName: name,
              status,
            });
            throw e;
          }
        }

        // Critical operation - must handle error
        await selectProjectMut({ projectName: name });
        await syncActiveProjectCache(name);
        await invalidateAfterSwitchSafe();
        showSuccess(`Project '${name}' created and activated`);
        navigate('/');
        window.dispatchEvent(new CustomEvent('ghsci:project-switched', { detail: { projectName: name } }));
      });
    } catch (error) {
      Logger.error('Failed to create and open project', error, {
        component: 'useProjectState',
        action: 'createAndOpen',
        projectName: name,
      });
      throw error; // Re-throw to let the UI handle it
    }
  }, [createProjectMut, selectProjectMut, syncActiveProjectCache, invalidateAfterSwitchSafe, showSuccess, navigate, withProjectTransition]);

  return { openProject, closeProject, createAndOpen } as const;
}
