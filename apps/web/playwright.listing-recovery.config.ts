import { defineConfig, devices } from '@playwright/test';

// This mocked browser proof must use its own build, port and disabled API proxy.
export default defineConfig({
  testDir: './e2e',
  testMatch: 'listing-confirm-recovery-mocked.spec.ts',
  timeout: 150_000,
  workers: 1,
  reporter: 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: 'http://127.0.0.1:3117',
    serviceWorkers: 'block',
  },
  webServer: {
    command: 'pnpm exec next dev --port 3117 --hostname 127.0.0.1',
    url: 'http://127.0.0.1:3117',
    reuseExistingServer: false,
    timeout: 180_000,
    env: {
      CIP_NEXT_DIST_DIR: '.tmp/listing-recovery-next',
      CIP_NEXT_TSCONFIG: 'tsconfig.listing-recovery-e2e.json',
      CIP_DISABLE_NEXT_API_PROXY: 'true',
      NEXT_PUBLIC_API_URL: '',
      NEXT_TELEMETRY_DISABLED: '1',
    },
  },
});
