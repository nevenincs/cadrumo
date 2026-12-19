import type { Meta, StoryObj } from "@storybook/react-vite";
import {
  AEAT_METHOD_LABEL,
  APODERADO_CONFIGURED,
  APODERADO_NONE,
  APODERADO_SCOPES,
  CERTIFICATE_SOURCES,
  DIAGNOSTICS,
  NO_CERTIFICATES,
} from "@/dev/aeatAccessFixture";
import { AccessDiagnosticsGroup } from "./AccessDiagnosticsGroup";
import { AeatSessionGroup } from "./AeatSessionGroup";
import { ApoderadoGroup } from "./ApoderadoGroup";
import { CertificateSourcesGroup } from "./CertificateSourcesGroup";

// Appearance only: the four groups of the AEAT access section together, for a
// made-up profile set up with a certificate and as an apoderado, and for one
// that has set up nothing yet. Nothing here acts.

const NOOP = () => undefined;
const PICK = () => Promise.resolve(null);

function Section({ configured }: { configured: boolean }) {
  return (
    <div className="grid max-w-3xl gap-4 p-4">
      <AeatSessionGroup
        session={{
          kind: "known",
          value: configured
            ? { provider: "certificate", persisted_session_state: "live" }
            : { provider: "", persisted_session_state: "no_provider" },
        }}
        methodLabel={configured ? AEAT_METHOD_LABEL : ""}
        onSignOut={NOOP}
        onReset={NOOP}
        onRefresh={NOOP}
      />
      <CertificateSourcesGroup
        sources={{
          kind: "known",
          value: configured ? CERTIFICATE_SOURCES : NO_CERTIFICATES,
        }}
        onPickFile={PICK}
        onRegister={NOOP}
        onSelect={NOOP}
        onCheck={NOOP}
        onRemove={NOOP}
        onSetSecret={NOOP}
        onRemoveSecret={NOOP}
        onRefresh={NOOP}
      />
      <ApoderadoGroup
        status={{
          kind: "known",
          value: configured ? APODERADO_CONFIGURED : APODERADO_NONE,
        }}
        scopes={{ kind: "known", value: APODERADO_SCOPES }}
        onConfigure={NOOP}
        onClear={NOOP}
        onCheck={NOOP}
        onRefresh={NOOP}
      />
      <AccessDiagnosticsGroup
        diagnostics={{ kind: "known", value: configured ? DIAGNOSTICS : [] }}
        onReport={NOOP}
        onRefresh={NOOP}
      />
    </div>
  );
}

const meta = {
  title: "Pages/Profile/AEAT access/Whole section",
  id: "profile-aeat-access-whole-section",
  component: Section,
} satisfies Meta<typeof Section>;
export default meta;
type Story = StoryObj<typeof meta>;

export const Configured: Story = {
  name: "Set up",
  args: { configured: true },
};

export const NothingYet: Story = {
  name: "Nothing set up yet",
  args: { configured: false },
};
