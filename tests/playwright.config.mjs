export default {
  testDir: './browser',
  timeout: 30_000,
  use: { browserName: 'chromium', headless: true },
  reporter: 'line',
};
