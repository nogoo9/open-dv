import { defineConfig, devices } from "@playwright/test";

const port = process.env.PORT ?? "4173";

export default defineConfig({
	testDir: "./e2e",
	testMatch: "**/*.pw.ts",
	timeout: 30_000,
	fullyParallel: false,
	workers: 1,
	use: {
		baseURL: `http://127.0.0.1:${port}`,
		trace: "retain-on-failure",
	},
	projects: [
		{
			name: "chromium",
			use: { ...devices["Desktop Chrome"] },
		},
	],
	webServer: {
		command: "bun run build && bun run preview",
		url: `http://127.0.0.1:${port}/open-dv/`,
		env: { OPENDV_SITE_BASE_PATH: "/open-dv", PORT: port },
		reuseExistingServer: !process.env.CI,
		timeout: 60_000,
	},
});
