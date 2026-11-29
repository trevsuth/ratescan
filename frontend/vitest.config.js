import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    environment: 'jsdom',
    coverage: {
      include: ['src/**/*.{js,jsx}'],
      reporter: [
        'text',
        ['lcovonly', { projectRoot: fileURLToPath(new URL('../', import.meta.url)) }],
      ],
    },
  },
});
