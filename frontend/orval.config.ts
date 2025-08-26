import { defineConfig } from 'orval';

export default defineConfig({
  ghsciapi: {
    input: {
      target: 'http://localhost:8000/openapi.json', // Your FastAPI server
    },
    output: {
      target: './src/generated/api.ts',
      client: 'react-query',
      override: {
        // Keep the configuration simple and valid
      },
    },
  },
});
