import type { ReactNode, RefObject } from "react";
import type { ModeloPort } from "@/shell/modelo";
import type { OutputLanguage } from "@/shell/modeloContract/modelo";
import type { ModeloDeclarationsListProjectionV1 } from "@/shell/modeloContract/modeloDeclarations";
import {
  useDeclarationsList,
  type ListMemory,
} from "../modelo/declarations/useDeclarationsList";

/** How the profile's returns stand, as the declarations list counts and
 * says it: overdue, still due, and not yet known to apply. */
export type CalendarStanding = Pick<
  ModeloDeclarationsListProjectionV1,
  | "overdue_count"
  | "overdue_count_words"
  | "due_count"
  | "due_count_words"
  | "undetermined_count"
  | "undetermined_count_words"
>;

/**
 * Reads the declarations list the declarations page reads, from the same
 * memory, and gives its counts to `children`: null until it is read, or
 * where it cannot be. The calendar says how things stand from these, so it
 * never counts its own range in place of the list.
 */
export function DeclarationsStanding({
  port,
  reader,
  language,
  shown,
  memory,
  children,
}: {
  port: ModeloPort;
  reader: string | null;
  language: OutputLanguage;
  shown: boolean;
  memory: RefObject<ListMemory>;
  children: (standing: CalendarStanding | null) => ReactNode;
}) {
  const { read } = useDeclarationsList(port, reader, language, shown, memory);
  return <>{children(read.list)}</>;
}
