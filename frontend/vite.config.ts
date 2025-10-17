import react from '@vitejs/plugin-react';
import path from 'path';
import { defineConfig } from 'vite';

// https://vite.dev/config/
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
      '@components': path.resolve(__dirname, './src/components'),
      '@pages': path.resolve(__dirname, './src/pages'),
      '@hooks': path.resolve(__dirname, './src/hooks'),
      '@services': path.resolve(__dirname, './src/services'),
      '@types': path.resolve(__dirname, './src/types'),
      '@utils': path.resolve(__dirname, './src/utils'),
      '@theme': path.resolve(__dirname, './src/theme'),
    },
  },
  server: {
    port: 3000,
    open: true,
    host: true,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
        secure: false,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
    // Increase chunk size warning limit
    chunkSizeWarningLimit: 1000,
    rollupOptions: {
      output: {
        manualChunks: (id) => {
          // Vendor chunks
          if (id.includes('node_modules')) {
            if (id.includes('react') || id.includes('react-dom')) {
              return 'react-vendor';
            }
            if (id.includes('@mui')) {
              return 'mui-vendor';
            }
            if (id.includes('@tanstack/react-query')) {
              return 'query-vendor';
            }
            if (id.includes('maplibre-gl') || id.includes('@maplibre')) {
              return 'map-vendor';
            }
            if (id.includes('axios')) {
              return 'axios-vendor';
            }
            if (id.includes('react-router')) {
              return 'router-vendor';
            }
            // Other vendor libraries
            return 'vendor';
          }

          // Feature-based chunks
          if (id.includes('/components/results/') || id.includes('/components/spatial/') || id.includes('/spatial/')) {
            return 'map-components';
          }
          if (id.includes('/components/common/') || id.includes('/components/indicators/')) {
            return 'form-components';
          }
          if (id.includes('/components/tasks/')) {
            return 'task-components';
          }
          if (id.includes('/generated/')) {
            return 'api-generated';
          }
        },
      },
    },
  },
  optimizeDeps: {
    include: [
      'react',
      'react-dom',
      '@mui/material',
      '@mui/icons-material',
      '@tanstack/react-query',
      'axios',
      'react-router-dom',
      'maplibre-gl' // Include MapLibre GL for proper bundling
    ],
  },
  // Define global constants for MapLibre GL
  define: {
    global: 'globalThis',
  },
});
