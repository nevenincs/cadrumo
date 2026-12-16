import type { StorybookConfig } from "@storybook/react-vite";
import { fileURLToPath } from "node:url";

// What the catalogue's server may read: this project, and the documentation's
// own static files, which hold the shell's typefaces and mark.
const frontend = fileURLToPath(new URL("..", import.meta.url));
const docsStatic = fileURLToPath(
  new URL("../../../../docs/_static", import.meta.url),
);

// The catalogue renders the application's own components with the
// application's own Vite configuration, theme and generated strings. It omits
// the product boundary, the documentation fixture server and the application
// server's port guard; its own fixed port is enforced by the catalogue runner.
const NOT_FOR_THE_CATALOGUE = new Set([
  "product-boundary",
  "development-docs-fixture",
  "desktop-server-ports",
]);

const config: StorybookConfig = {
  // The application's components and the catalogue's foundations; design
  // prototypes under src/dev/prototypes are not what the application draws.
  stories: [
    "../src/components/**/*.stories.tsx",
    "../src/dev/catalogue/**/*.stories.tsx",
  ],
  addons: ["@storybook/addon-a11y"],
  framework: {
    name: "@storybook/react-vite",
    options: { builder: { configLoader: "runner" } },
  },
  core: {
    disableTelemetry: true,
    enableCrashReports: false,
    disableWhatsNewNotifications: true,
  },
  viteFinal(base) {
    return {
      ...base,
      plugins: (base.plugins ?? [])
        .flat()
        .filter(
          (plugin) =>
            !(
              plugin &&
              typeof plugin === "object" &&
              "name" in plugin &&
              NOT_FOR_THE_CATALOGUE.has(plugin.name)
            ),
        ),
      build: { ...base.build, rolldownOptions: undefined },
      server: {
        ...base.server,
        fs: {
          ...base.server?.fs,
          allow: [...(base.server?.fs?.allow ?? []), frontend, docsStatic],
        },
      },
    };
  },
};

export default config;
