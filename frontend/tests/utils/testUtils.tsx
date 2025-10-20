import { ThemeProvider } from '@mui/material/styles';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, type RenderOptions } from '@testing-library/react';
import { ReactElement, ReactNode } from 'react';
import { BrowserRouter } from 'react-router-dom';
import { appTheme } from '../../src/theme/appTheme';

// Create a custom render function that includes providers
const AllTheProviders = ({ children }: { children: ReactNode }) => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        gcTime: 0,
      },
      mutations: {
        retry: false,
      },
    },
  });

  return (
    <BrowserRouter>
      <QueryClientProvider client={queryClient}>
        <ThemeProvider theme={appTheme}>
          {children}
        </ThemeProvider>
      </QueryClientProvider>
    </BrowserRouter>
  );
};

const customRender = (
  ui: ReactElement,
  options?: Omit<RenderOptions, 'wrapper'>
) => render(ui, { wrapper: AllTheProviders, ...options });

// Mock factories for common API responses
export const mockApiResponses = {
  project: {
    active: { name: 'test-project' },
    list: [
      { name: 'project1', created_at: '2024-01-01T00:00:00Z' },
      { name: 'project2', created_at: '2024-01-02T00:00:00Z' },
    ],
  },

  settings: {
    config: {
      region: { type: 'place', place: 'New York, NY' },
      osm: { file: 'test.osm.pbf' },
      pois: { file: 'test.pois.csv' },
      population: { file: 'test.population.tif' },
    },
    raw: { content: 'region:\n  type: place\n  place: "New York, NY"' },
  },

  tasks: {
    list: [
      {
        id: 'task-1',
        name: 'Test Task',
        status: 'completed',
        created_at: '2024-01-01T00:00:00Z',
        completed_at: '2024-01-01T01:00:00Z',
      },
      {
        id: 'task-2',
        name: 'Another Task',
        status: 'running',
        created_at: '2024-01-01T00:00:00Z',
      },
    ],
  },

  indicators: {
    list: [
      {
        id: 'indicator-1',
        name: 'Test Indicator',
        description: 'A test indicator',
        parameters: {},
      },
    ],
  },

  results: {
    list: [
      {
        id: 'result-1',
        indicator_id: 'indicator-1',
        status: 'completed',
        created_at: '2024-01-01T00:00:00Z',
      },
    ],
  },
};

// Mock SSE events
export const mockSSEEvents = {
  taskUpdate: {
    type: 'task_update',
    data: {
      id: 'task-1',
      status: 'completed',
      progress: 100,
    },
  },

  taskCreated: {
    type: 'task_created',
    data: {
      id: 'task-2',
      name: 'New Task',
      status: 'pending',
    },
  },
};

// Helper to create mock functions with proper typing
export const createMockFunction = <T extends (...args: any[]) => any>(
  implementation?: T
): jest.MockedFunction<T> => {
  return vi.fn(implementation) as jest.MockedFunction<T>;
};

// Helper to wait for async operations
export const waitFor = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));

// Helper to create mock error
export const createMockError = (message: string, status?: number) => {
  const error = new Error(message);
  if (status) {
    (error as any).response = { status };
  }
  return error;
};

// Helper to mock console methods
export const mockConsole = {
  error: vi.fn(),
  warn: vi.fn(),
  log: vi.fn(),
  info: vi.fn(),
};

// Helper to restore console methods
export const restoreConsole = () => {
  vi.restoreAllMocks();
};

// Re-export everything from @testing-library/react
export * from '@testing-library/react';

// Override render method
export { customRender as render };
