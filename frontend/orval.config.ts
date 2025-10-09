import { defineConfig } from 'orval';

export default defineConfig({
  ghsciapi: {
    input: {
      target: 'http://localhost:8000/openapi.json',
    },
    output: {
      target: './src/generated/api.ts',
      client: 'react-query',
      override: {
        mutator: {
          path: './src/lib/orvalClient.ts',
          name: 'customInstance',
        },
        query: {
          useQuery: true,
          useInfinite: false,
        },
      },
    },
  },
});
