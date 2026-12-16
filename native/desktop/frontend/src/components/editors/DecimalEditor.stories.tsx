import type { Meta, StoryObj } from "@storybook/react-vite";
import { EditorSpecimens } from "@/dev/catalogue/EditorSpecimens";

const meta = {
  title: "Components/Editors/Decimal",
  id: "editors-decimal",
  parameters: { surface: "card" },
} satisfies Meta;
export default meta;
type Story = StoryObj<typeof meta>;

export const States: Story = {
  render: () => (
    <EditorSpecimens
      field={{ kind: "decimal" }}
      label="Quantity"
      filled="1234.123456"
      invalid="abc"
      error="Not a number."
    />
  ),
};
