import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    environment: 'jsdom',
    coverage: {
      include: ['src/**/*.{js,jsx}'],
      thresholds: { lines: 80, statements: 80, functions: 80, branches: 80 },
      reporter: [
        'text',
        ['lcovonly', { projectRoot: fileURLToPath(new URL('../', import.meta.url)) }],
      ],
    },
  },
});
