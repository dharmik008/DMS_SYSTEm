import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

/**
 *  npm run dev          → local demo page (index.html) with hot reload
 *  npm run build:embed  → dist/embed/caryanams-chat.js  (one <script> tag; React bundled; Shadow DOM)
 *  npm run build:lib    → dist/lib/caryanams-chat.es.js + style.css (import into an existing React app)
 */
export default defineConfig(({ mode }) => {
  if (mode === 'embed') {
    return {
      plugins: [react()],
      define: { 'process.env.NODE_ENV': JSON.stringify('production') },
      build: {
        outDir: 'dist/embed',
        emptyOutDir: true,
        cssCodeSplit: false,
        lib: {
          entry: 'src/embed.jsx',
          name: 'CaryanamsChat',
          formats: ['iife'],
          fileName: () => 'caryanams-chat.js',
        },
      },
    };
  }
  if (mode === 'lib') {
    return {
      plugins: [react()],
      build: {
        outDir: 'dist/lib',
        emptyOutDir: true,
        lib: {
          entry: 'src/index.js',
          formats: ['es'],
          fileName: () => 'caryanams-chat.es.js',
        },
        rollupOptions: {
          external: ['react', 'react-dom', 'react/jsx-runtime'],
        },
      },
    };
  }
  return {
    plugins: [react()],
    server: { port: 5173 },
  };
});
