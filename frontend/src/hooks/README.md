# Hook Patterns Documentation

This document outlines the standardized patterns for React hooks in the GHSCI frontend application.

## Server State Management

**Use React Query exclusively for server state**

```typescript
// ✅ Good: Use React Query for server state
const { data, isLoading, error } = useQuery({
  queryKey: ['tasks'],
  queryFn: () => TaskService.listTasks(),
});

// ❌ Bad: Don't use useState for server state
const [tasks, setTasks] = useState([]);
```

## UI State Management

**Use useState with useCallback for UI state**

```typescript
// ✅ Good: UI state with useCallback
const [isOpen, setIsOpen] = useState(false);
const handleToggle = useCallback(() => {
  setIsOpen(prev => !prev);
}, []);

// ❌ Bad: Inline functions without useCallback
const handleToggle = () => setIsOpen(prev => !prev);
```

## Complex State Management

**Use useReducer for complex state with typed actions**

```typescript
// ✅ Good: Complex state with useReducer
type State = {
  items: Item[];
  loading: boolean;
  error: string | null;
};

type Action =
  | { type: 'LOADING_START' }
  | { type: 'LOADING_SUCCESS'; payload: Item[] }
  | { type: 'LOADING_ERROR'; payload: string };

const reducer = (state: State, action: Action): State => {
  switch (action.type) {
    case 'LOADING_START':
      return { ...state, loading: true, error: null };
    case 'LOADING_SUCCESS':
      return { ...state, loading: false, items: action.payload };
    case 'LOADING_ERROR':
      return { ...state, loading: false, error: action.payload };
    default:
      return state;
  }
};

const [state, dispatch] = useReducer(reducer, initialState);
```

## Side Effects

**Use useEffect with proper cleanup**

```typescript
// ✅ Good: Proper cleanup
useEffect(() => {
  const subscription = someService.subscribe(handleUpdate);
  return () => subscription.unsubscribe();
}, [handleUpdate]);

// ❌ Bad: Missing cleanup
useEffect(() => {
  someService.subscribe(handleUpdate);
}, [handleUpdate]);
```

## Custom Hooks

**Follow these patterns for custom hooks**

```typescript
// ✅ Good: Custom hook with proper typing
interface UseCustomHookOptions {
  enabled?: boolean;
  onSuccess?: (data: any) => void;
  onError?: (error: Error) => void;
}

interface UseCustomHookReturn {
  data: any;
  loading: boolean;
  error: Error | null;
  refetch: () => void;
}

export function useCustomHook(options: UseCustomHookOptions = {}): UseCustomHookReturn {
  // Implementation
}
```

## Performance Optimization

**Use memoization appropriately**

```typescript
// ✅ Good: Memoize expensive calculations
const expensiveValue = useMemo(() => {
  return computeExpensiveValue(data);
}, [data]);

// ✅ Good: Memoize callbacks that are passed as props
const handleClick = useCallback((id: string) => {
  onItemClick(id);
}, [onItemClick]);

// ❌ Bad: Over-memoization
const simpleValue = useMemo(() => data.length, [data]); // Unnecessary
```

## Error Handling

**Always handle errors gracefully**

```typescript
// ✅ Good: Error handling in custom hooks
export function useDataFetching() {
  const [data, setData] = useState(null);
  const [error, setError] = useState<Error | null>(null);
  const [loading, setLoading] = useState(false);

  const fetchData = useCallback(async () => {
    try {
      setLoading(true);
      setError(null);
      const result = await api.getData();
      setData(result);
    } catch (err) {
      setError(err instanceof Error ? err : new Error('Unknown error'));
    } finally {
      setLoading(false);
    }
  }, []);

  return { data, error, loading, fetchData };
}
```

## Dependencies

**Always include all dependencies in useEffect and useCallback**

```typescript
// ✅ Good: Complete dependencies
useEffect(() => {
  fetchData(id, options);
}, [id, options, fetchData]);

// ❌ Bad: Missing dependencies
useEffect(() => {
  fetchData(id, options);
}, [id]); // Missing options and fetchData
```

## Naming Conventions

- Custom hooks should start with `use`
- Use descriptive names: `useTasksQuery`, `useProjectTransition`
- Avoid generic names: `useData`, `useState`
- Use consistent patterns: `use[Feature][Action]`

## Testing Hooks

**Test hooks with React Testing Library**

```typescript
// ✅ Good: Testing custom hooks
import { renderHook, act } from '@testing-library/react';
import { useCustomHook } from './useCustomHook';

test('should handle loading state', () => {
  const { result } = renderHook(() => useCustomHook());

  expect(result.current.loading).toBe(false);

  act(() => {
    result.current.fetchData();
  });

  expect(result.current.loading).toBe(true);
});
```
