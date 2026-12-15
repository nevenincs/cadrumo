/** A declaration's modelo number as every declarations list draws it: a
 * bordered mark that keeps one width whatever the number. */
export function ModeloMark({ modelo }: { modelo: string }) {
  return (
    <span className="flex h-8 w-12 items-center justify-center rounded-md border border-border-strong font-mono text-base font-semibold">
      {modelo}
    </span>
  );
}
