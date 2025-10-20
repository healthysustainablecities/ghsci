import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { renderHook } from '@testing-library/react';
import { BrowserRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Logger } from '../../utils/logger';
import { useProjectState } from '../useProjectState';

// Mock dependencies
vi.mock('../../utils/logger', () => ({
  Logger: {
    warn: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}));

vi.mock('../../services/TaskService', () => ({
  TaskService: {
    onProjectSwitch: vi.fn(),
  },
}));

vi.mock('../../lib/queryClient', () => ({
  reactQueryClient: {
    setQueryData: vi.fn(),
    invalidateQueries: vi.fn(),
    refetchQueries: vi.fn(),
  },
}));

vi.mock('../../lib/invalidateAfterProjectSwitch', () => ({
  invalidateAfterSwitch: vi.fn(),
}));

// Mock react-router-dom
const mockNavigate = vi.fn();
vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

// Mock useProjectTransition
const mockWithProjectTransition = vi.fn();
vi.mock('../useProjectTransition', () => ({
  useProjectTransition: () => ({
    withProjectTransition: mockWithProjectTransition,
  }),
}));

// Mock useToast
const mockShowSuccess = vi.fn();
vi.mock('../useToast', () => ({
  useToast: () => ({
    showSuccess: mockShowSuccess,
  }),
}));

// Mock API hooks
const mockSelectProjectMut = vi.fn();
const mockClearActiveProjectMut = vi.fn();
const mockCreateProjectMut = vi.fn();

vi.mock('../../generated/api', () => ({
  useSelectActiveProjectApiV1ProjectsProjectNameSelectPost: () => ({
    mutateAsync: mockSelectProjectMut,
  }),
  useClearActiveProjectApiV1ProjectsActiveDelete: () => ({
    mutateAsync: mockClearActiveProjectMut,
  }),
  useCreateProjectApiV1ProjectsPost: () => ({
    mutateAsync: mockCreateProjectMut,
  }),
}));

describe('useProjectState', () => {
  let queryClient: QueryClient;

  beforeEach(() => {
    queryClient = new QueryClient({
      defaultOptions: {
        queries: { retry: false },
        mutations: { retry: false },
      },
    });

    vi.clearAllMocks();
    mockWithProjectTransition.mockImplementation((label: string, fn: () => Promise<void>) => fn());
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <BrowserRouter>
      <QueryClientProvider client={queryClient}>
        {children}
      </QueryClientProvider>
    </BrowserRouter>
  );

  describe('openProject', () => {
    it('should open project successfully', async () => {
      const { result } = renderHook(() => useProjectState(), { wrapper });

      await result.current.openProject('test-project');

      expect(mockSelectProjectMut).toHaveBeenCalledWith({ projectName: 'test-project' });
      expect(mockShowSuccess).toHaveBeenCalledWith("Project 'test-project' opened successfully");
      expect(mockNavigate).toHaveBeenCalledWith('/');
    });

    it('should handle errors and log them', async () => {
      const error = new Error('Failed to open project');
      mockSelectProjectMut.mockRejectedValueOnce(error);

      const { result } = renderHook(() => useProjectState(), { wrapper });

      await expect(result.current.openProject('test-project')).rejects.toThrow('Failed to open project');

      expect(Logger.error).toHaveBeenCalledWith(
        'Failed to open project',
        error,
        expect.objectContaining({
          component: 'useProjectState',
          action: 'openProject',
          projectName: 'test-project',
        })
      );
    });

  });

  describe('closeProject', () => {
    it('should close project successfully', async () => {
      const { result } = renderHook(() => useProjectState(), { wrapper });

      await result.current.closeProject();

      expect(mockClearActiveProjectMut).toHaveBeenCalled();
      expect(mockShowSuccess).toHaveBeenCalledWith('Project closed successfully');
      expect(mockNavigate).toHaveBeenCalledWith('/');
    });

    it('should handle errors and log them', async () => {
      const error = new Error('Failed to close project');
      mockClearActiveProjectMut.mockRejectedValueOnce(error);

      const { result } = renderHook(() => useProjectState(), { wrapper });

      await expect(result.current.closeProject()).rejects.toThrow('Failed to close project');

      expect(Logger.error).toHaveBeenCalledWith(
        'Failed to close project',
        error,
        expect.objectContaining({
          component: 'useProjectState',
          action: 'closeProject',
        })
      );
    });
  });

  describe('createAndOpen', () => {
    it('should create and open project successfully', async () => {
      const payload = { name: 'test-project', description: 'Test project' };
      const { result } = renderHook(() => useProjectState(), { wrapper });

      await result.current.createAndOpen('test-project', payload);

      expect(mockCreateProjectMut).toHaveBeenCalledWith({ data: payload });
      expect(mockSelectProjectMut).toHaveBeenCalledWith({ projectName: 'test-project' });
      expect(mockShowSuccess).toHaveBeenCalledWith("Project 'test-project' created and activated");
    });

    it('should handle project already exists error gracefully', async () => {
      const payload = { name: 'test-project', description: 'Test project' };
      const error = {
        response: {
          status: 409,
          data: { detail: 'Project already exists' }
        }
      };
      mockCreateProjectMut.mockRejectedValueOnce(error);

      const { result } = renderHook(() => useProjectState(), { wrapper });

      await result.current.createAndOpen('test-project', payload);

      expect(Logger.info).toHaveBeenCalledWith(
        'Project already exists, proceeding to select',
        expect.objectContaining({
          component: 'useProjectState',
          action: 'createAndOpen',
          projectName: 'test-project',
          status: 409,
        })
      );
      expect(mockSelectProjectMut).toHaveBeenCalledWith({ projectName: 'test-project' });
    });

    it('should rethrow validation errors', async () => {
      const payload = { name: 'test-project', description: 'Test project' };
      const error = {
        response: {
          status: 422,
          data: { detail: 'Validation error' }
        }
      };
      mockCreateProjectMut.mockRejectedValueOnce(error);

      const { result } = renderHook(() => useProjectState(), { wrapper });

      await expect(result.current.createAndOpen('test-project', payload)).rejects.toThrow();

      expect(Logger.error).toHaveBeenCalledWith(
        'Project creation failed with validation error',
        error,
        expect.objectContaining({
          component: 'useProjectState',
          action: 'createAndOpen',
          projectName: 'test-project',
          status: 422,
        })
      );
    });

  });
});
