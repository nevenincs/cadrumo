import { useEffect, useRef, useState } from "react";
import { emptyDraft, type InvoiceDraft } from "./invoiceModel";

let lineKeys = 0;
export const nextLineKey = () => {
  lineKeys += 1;
  return `line-${lineKeys}`;
};

/** Initializes a new draft, adopting late served defaults without marking it dirty. */
export function useInvoiceEditorDraft(
  defaultClass: string | null,
  defaultCurrency: string | null = null,
) {
  const [draft, setDraft] = useState<InvoiceDraft>(() =>
    emptyDraft(nextLineKey(), defaultClass, defaultCurrency),
  );
  const initialDraft = useRef(JSON.stringify(draft));
  // The vocabulary can arrive after the draft opened: the served default
  // fills a class still unchosen, and the draft as opened takes it too, so
  // the fill is not an edit.
  useEffect(() => {
    if (draft.invoiceClass !== "" || defaultClass === null) return;
    const served = defaultClass;
    setDraft((held) =>
      held.invoiceClass === "" ? { ...held, invoiceClass: served } : held,
    );
    const asOpened: InvoiceDraft = JSON.parse(initialDraft.current);
    initialDraft.current = JSON.stringify({
      ...asOpened,
      invoiceClass: served,
    });
  }, [draft.invoiceClass, defaultClass]);
  // The ledger's own currency, once served, fills a currency nobody typed in.
  const currencyOffered = useRef(defaultCurrency !== null);
  useEffect(() => {
    if (currencyOffered.current || defaultCurrency === null) return;
    currencyOffered.current = true;
    const served = defaultCurrency;
    setDraft((held) =>
      held.currency === "" ? { ...held, currency: served } : held,
    );
    const asOpened: InvoiceDraft = JSON.parse(initialDraft.current);
    if (asOpened.currency === "")
      initialDraft.current = JSON.stringify({ ...asOpened, currency: served });
  }, [defaultCurrency]);

  return {
    draft,
    setDraft,
    dirty: JSON.stringify(draft) !== initialDraft.current,
  };
}
