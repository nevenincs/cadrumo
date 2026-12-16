import type { Meta, StoryObj } from "@storybook/react-vite";
import { EditorSpecimens } from "@/dev/catalogue/EditorSpecimens";

const meta = {
  title: "Components/Editors/Integer",
  id: "editors-integer",
  parameters: { surface: "card" },
} satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const States: Story = {
  render: () => (
    <EditorSpecimens
      field={{ kind: "integer" }}
      label="Years"
      filled="9007199254740993"
      invalid="1.5"
      error="Not a whole number."
    />
  ),
};
